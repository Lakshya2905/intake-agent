"""LangGraph orchestration for the intake agent.

Design rules honored:
- Every stage function (extract, validate, classify) is imported UNCHANGED from
  the existing modules. Nodes are thin wrappers. LangGraph orchestrates; it
  does not think.
- Checkpointer (SQLite here, Postgres in production, same interface) persists
  state at every node boundary = the action ledger. Every run reconstructable.
- interrupt() at the review gate = escalation with context. The same mechanism
  provides node-level stop anywhere via interrupt_before.
- Typed state = the schema contract. Confidence, flags, and provenance are
  fields in the state, not side files.

Run: python graph.py            (dev data, halts at review, resumes approved)
     see demo_graph.py for the ledger reconstruction demo
"""
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import TypedDict, Optional

import pandas as pd
from langgraph.graph import StateGraph, START, END
from langgraph.types import interrupt, Command

import record_store as rs
import review_queue
import units
from config import open_checkpointer, describe
from extractor import extract
from classifier import validate, classify

ROOT = Path(__file__).parent


# ---------------- Typed state: the schema contract ----------------
class IntakeState(TypedDict, total=False):
    incoming_dir: str
    staged_dir: str
    boundary_margin: float
    files: list          # [{name, sha16, action}]
    exceptions: list     # [{file, reason, action}] exception lane
    records: list        # canonical rows incl. confidence, flags, provenance
    mapping_reports: list
    record_store_path: str
    batch_id: str
    effective_at_by_file: dict   # {source_file: [iso, effective_at_source]}
    provenance_by_file: dict     # {source_file: extractor mapping report}
    conflicts: dict              # {"sku_id|field": [disagreeing values]}
    observations_written: int
    velocity_cuts: dict
    staged_summary: dict
    review_decision: dict     # {approved, reviewer, at}
    submitted_count: int


def _df_to_records(df: pd.DataFrame) -> list:
    return json.loads(df.to_json(orient="records"))


def _records_to_df(records: list) -> pd.DataFrame:
    return pd.DataFrame(records)


# ---------------- Nodes (thin wrappers, logic lives in modules) ----------------

def node_ingest_dedupe(state: IntakeState) -> IntakeState:
    seen, files, exceptions, frames, reports = {}, [], [], [], []
    effective, provenance = {}, {}
    for path in sorted(Path(state["incoming_dir"]).iterdir()):
        h = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
        if h in seen:
            files.append({"name": path.name, "sha16": h,
                          "action": f"DUPLICATE of {seen[h]} - dropped and logged"})
            continue
        seen[h] = path.name
        try:
            df = pd.read_excel(path) if path.suffix.lower() in (".xlsx", ".xls") \
                else pd.read_csv(path)
        except Exception as e:  # exception lane: park, never vanish
            exceptions.append({"file": path.name, "reason": str(e),
                               "action": "parked for human attention"})
            continue
        files.append({"name": path.name, "sha16": h, "action": "ingested"})
        # provenance is resolved while the raw frame and the file are both in
        # hand: a declared "as of" column wins, the file's own unambiguous
        # rows settle its date convention, mtime stands in otherwise
        effective[path.name] = list(rs.file_effective_at(df, path))
        canon, report = extract(df, path.name)
        frames.append(canon)
        reports.append(report)
        provenance[path.name] = report
    records = _df_to_records(pd.concat(frames, ignore_index=True)) if frames else []
    return {"files": files, "exceptions": exceptions, "records": records,
            "mapping_reports": reports, "effective_at_by_file": effective,
            "provenance_by_file": provenance}


def node_merge(state: IntakeState) -> IntakeState:
    """Write this batch to the record store and compute conflict status.

    Nothing is approved here and nothing is chosen between disagreeing values.
    Observations land as proposed, which is why the current-record view is
    legitimately empty until a human approves on the dashboard. During the
    transition the graph keeps flowing the extracted rows; the store is being
    populated alongside them.
    """
    batch_id = state.get("batch_id") or f"batch-{datetime.now(timezone.utc).isoformat()}"
    store_path = state.get("record_store_path") or str(rs.DEFAULT_STORE)
    conn = rs.open_store(store_path)
    try:
        written = rs.record_batch(conn, state.get("records", []), batch_id,
                                  {k: tuple(v) for k, v in
                                   state.get("effective_at_by_file", {}).items()},
                                  state.get("provenance_by_file"))
        conflicts = rs.detect_conflicts(conn, batch_id)
    finally:
        conn.close()
    return {"batch_id": batch_id, "observations_written": written,
            "conflicts": {f"{sku}|{field}": vals
                          for (sku, field), vals in conflicts.items()}}


def node_validate(state: IntakeState) -> IntakeState:
    df = validate(_records_to_df(state["records"]))
    # conflicts are a validation finding, so they join the flags here rather
    # than being overwritten by validate()'s fresh computation
    conflicts = {tuple(k.split("|", 1)): v
                 for k, v in (state.get("conflicts") or {}).items()}
    df = rs.annotate_conflicts(df, conflicts)
    # an assumed unit is a validation finding too, and flagging it here is what
    # makes AUTO-OK unreachable for those rows by construction
    df = units.annotate_unit_assumptions(
        df, {name: (report or {}).get("field_unit_source")
             for name, report in (state.get("provenance_by_file") or {}).items()})
    return {"records": _df_to_records(df)}


def node_classify(state: IntakeState) -> IntakeState:
    df, cuts = classify(_records_to_df(state["records"]),
                        state.get("boundary_margin", 0.05))
    # Precedence: a live human tier override outranks the computed tier. One
    # that has been invalidated by an approved basis change does not.
    conn = rs.open_store(state.get("record_store_path") or str(rs.DEFAULT_STORE))
    try:
        df = review_queue.apply_tier_precedence(df, conn)
    finally:
        conn.close()
    return {"records": _df_to_records(df), "velocity_cuts": cuts}


def node_stage(state: IntakeState) -> IntakeState:
    df = _records_to_df(state["records"])
    staged = Path(state["staged_dir"])
    staged.mkdir(parents=True, exist_ok=True)
    cols_first = ["review_status", "sku_id", "description", "tier", "velocity_band",
                  "handling_group", "confidence", "near_boundary", "alt_tier",
                  "reason", "validation_flags", "unit_weight_lb", "unit_length_in",
                  "unit_width_in", "unit_height_in", "monthly_outbound", "source_file"]
    ordered = [c for c in cols_first if c in df.columns] + \
              [c for c in df.columns if c not in cols_first]
    df[ordered].to_csv(staged / "staged_review.csv", index=False)
    summary = {
        "records": len(df),
        "needs_review": int((df["review_status"] == "NEEDS REVIEW").sum()),
        "blocked": int(df["blocked"].sum()),
        "clean_pending": int((df["review_status"] == "AUTO-OK PENDING APPROVAL").sum()),
        "exceptions": len(state.get("exceptions", [])),
        "duplicates_dropped": sum(1 for f in state["files"] if "DUPLICATE" in f["action"]),
    }
    return {"staged_summary": summary}


def node_review_gate(state: IntakeState) -> IntakeState:
    """Escalation WITH context: everything the reviewer needs rides in the
    interrupt payload. The graph halts here; a checkpoint is persisted; the
    reviewer resumes with a decision. No re-investigation."""
    df = _records_to_df(state["records"])
    flagged = df[df["review_status"] == "NEEDS REVIEW"]
    context = {
        "summary": state["staged_summary"],
        "flagged_sample": flagged[["sku_id", "tier", "alt_tier", "confidence",
                                   "reason"]].head(10).to_dict(orient="records"),
        "question": "Approve clean records for submission? Flagged records stay staged for the review UI.",
    }
    decision = interrupt(context)
    return {"review_decision": {**decision,
                                "at": datetime.now(timezone.utc).isoformat()}}


def node_submit(state: IntakeState) -> IntakeState:
    if not state.get("review_decision", {}).get("approved"):
        return {"submitted_count": 0}
    df = _records_to_df(state["records"])
    clean = df[df["review_status"] == "AUTO-OK PENDING APPROVAL"].copy()
    clean["approved_by"] = state["review_decision"].get("reviewer", "unknown")
    clean["approved_at"] = state["review_decision"]["at"]
    out = Path(state["staged_dir"]) / "submitted.csv"
    clean.to_csv(out, mode="a", index=False, header=not out.exists())
    return {"submitted_count": len(clean)}


def route_after_ingest(state: IntakeState) -> str:
    return "merge" if state.get("records") else END


# ---------------- Graph assembly ----------------

def build_graph(checkpointer=None):
    g = StateGraph(IntakeState)
    g.add_node("ingest_dedupe", node_ingest_dedupe)
    g.add_node("merge", node_merge)
    g.add_node("validate", node_validate)
    g.add_node("classify", node_classify)
    g.add_node("stage", node_stage)
    g.add_node("review_gate", node_review_gate)
    g.add_node("submit", node_submit)
    g.add_edge(START, "ingest_dedupe")
    g.add_conditional_edges("ingest_dedupe", route_after_ingest,
                            {"merge": "merge", END: END})
    g.add_edge("merge", "validate")
    g.add_edge("validate", "classify")
    g.add_edge("classify", "stage")
    g.add_edge("stage", "review_gate")
    g.add_edge("review_gate", "submit")
    g.add_edge("submit", END)
    return g.compile(checkpointer=checkpointer)


def _invoke(checkpointer, incoming, staged, thread_id, auto_approve,
            record_store_path=None):
    app = build_graph(checkpointer)
    cfg = {"configurable": {"thread_id": thread_id}}
    result = app.invoke({"incoming_dir": str(incoming), "staged_dir": str(staged),
                         "boundary_margin": 0.05, "batch_id": thread_id,
                         "record_store_path": str(record_store_path
                                                  or rs.DEFAULT_STORE)}, cfg)
    if "__interrupt__" in result and auto_approve is not None:
        result = app.invoke(Command(resume=auto_approve), cfg)
    return app, cfg, result


def run_graph(incoming, staged, thread_id=None, auto_approve=None,
              checkpointer=None, record_store_path=None):
    """Run a batch. Halts at the review gate; if auto_approve is provided
    (e.g. for evals), resumes immediately with that decision.

    The ledger backend comes from config (SQLite by default, Postgres when
    INTAKE_CHECKPOINTER=postgres). Pass an explicit checkpointer to override,
    which is what the demos do with their own throwaway ledgers.
    """
    thread_id = thread_id or f"batch-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    if checkpointer is not None:
        return _invoke(checkpointer, incoming, staged, thread_id, auto_approve,
                       record_store_path)
    with open_checkpointer() as ckpt:
        return _invoke(ckpt, incoming, staged, thread_id, auto_approve,
                       record_store_path)


if __name__ == "__main__":
    print(describe())
    app, cfg, result = run_graph(ROOT / "data" / "incoming", ROOT / "data" / "staged",
                                 auto_approve={"approved": True, "reviewer": "dev-run"})
    print("Summary:", json.dumps(result.get("staged_summary", {}), indent=2))
    print("Submitted:", result.get("submitted_count"))
    print("Ledger thread:", cfg["configurable"]["thread_id"])
