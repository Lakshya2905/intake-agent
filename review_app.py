"""Human review interface for graph-orchestrated intake runs. Run with:
    streamlit run review_app.py

This screen is the only path from staged to submitted. It reads directly from
the LangGraph action ledger (the configured checkpointer, SQLite by default
and Postgres in production), not from CSV side files.
Each batch halts at the review gate via interrupt() and persists a checkpoint.
Approving here resumes that exact thread, so the graph's submit node performs
the write with the reviewer and timestamp attached. No re-investigation, and
the human gate stays on the critical path by construction.

Overrides require a reason code and are logged as training signal (stage 9,
Learn). Consistent with the graph, an override is a recorded signal, not a
mutation of what gets submitted: only clean records are submitted, flagged
records stay staged for continued review.
"""
import json
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import streamlit as st
from langgraph.types import Command

from config import open_checkpointer, describe
from graph import build_graph

ROOT = Path(__file__).parent
OVERRIDES = ROOT / "data" / "staged" / "override_log.jsonl"

TIERS = ["Small Standard", "Large Standard", "Heavy Standard",
         "Small Bulky", "Large Bulky", "Extra-Large"]
REASON_CODES = ["measurement corrected at dock", "source data wrong",
                "customer confirmed spec", "rounding, trust source",
                "packaging changes effective tier", "other (note below)"]


# ---------------- Ledger access (pure, no Streamlit) ----------------

def open_ledger_app():
    """Bind a compiled graph to the configured checkpointer. Returns the app
    and an ExitStack holding the connection open, so the caller controls its
    lifetime; Streamlit keeps it for the life of the session."""
    stack = ExitStack()
    return build_graph(stack.enter_context(open_checkpointer())), stack


def thread_ids(app):
    """Distinct thread ids present in the ledger, most recent first."""
    seen = []
    for ct in app.checkpointer.list(None):
        tid = ct.config["configurable"]["thread_id"]
        if tid not in seen:
            seen.append(tid)
    return seen


def pending_reviews(app):
    """Threads halted at the review gate, awaiting a decision. A thread is
    pending when its next step is the review gate and an interrupt is parked
    there. Terminal (already submitted) threads are excluded."""
    out = []
    for tid in thread_ids(app):
        cfg = {"configurable": {"thread_id": tid}}
        snap = app.get_state(cfg)
        parked = [t for t in snap.tasks if t.interrupts]
        if snap.next == ("review_gate",) and parked:
            out.append({
                "thread_id": tid,
                "cfg": cfg,
                "context": parked[0].interrupts[0].value,
                "records": snap.values.get("records", []),
            })
    return out


def resume_with_decision(app, cfg, decision):
    """Resume a parked thread with the reviewer's decision. The graph's review
    node stamps the timestamp and the submit node does the write."""
    return app.invoke(Command(resume=decision), cfg)


# ---------------- UI ----------------

def main():
    st.set_page_config(page_title="Intake Review", layout="wide")
    st.title("Document Intake Agent: Human Review")
    st.caption("Nothing reaches downstream systems without approval on this "
               "screen. v1 runs at 100% review. Approving resumes the graph "
               "thread that raised the review interrupt.")

    st.caption(describe())

    app, _ledger = open_ledger_app()
    reviews = pending_reviews(app)

    if not reviews:
        st.info("No batches awaiting review in the ledger. Run a batch that "
                "halts at the review gate (graph.py with no auto-approve) to "
                "populate this queue.")
        st.stop()

    labels = {f"{r['thread_id']}  ({r['context']['summary'].get('records', 0)} records, "
              f"{r['context']['summary'].get('needs_review', 0)} to review)": r
              for r in reviews}
    chosen = st.selectbox(f"Batch awaiting review ({len(reviews)})", list(labels))
    review = labels[chosen]
    cfg = review["cfg"]
    summary = review["context"]["summary"]
    df = pd.DataFrame(review["records"])

    # ---- summary bar (from graph state, not a CSV) ----
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Staged records", summary.get("records", len(df)))
    c2.metric("Needs review", summary.get("needs_review",
              int((df["review_status"] == "NEEDS REVIEW").sum())))
    c3.metric("Blocked", summary.get("blocked", int(df["blocked"].sum())))
    c4.metric("Clean, pending approval", summary.get("clean_pending",
              int((df["review_status"] == "AUTO-OK PENDING APPROVAL").sum())))

    view = st.radio("Queue", ["Needs review first", "Blocked", "All"], horizontal=True)
    if view == "Needs review first":
        df_v = df.sort_values(["near_boundary", "confidence"], ascending=[False, True])
    elif view == "Blocked":
        df_v = df[df["blocked"]]
    else:
        df_v = df

    st.divider()

    # ---- record-by-record review for flagged items ----
    flagged = df_v[df_v["review_status"] == "NEEDS REVIEW"]
    st.subheader(f"Boundary and flag queue ({len(flagged)})")
    for idx, row in flagged.head(25).iterrows():
        with st.expander(f"{row['sku_id']}  |  {row.get('description','')}  |  "
                         f"suggested: {row['tier']}  (conf {row['confidence']})"):
            a, b = st.columns([2, 1])
            with a:
                st.write(f"**Why flagged:** {row['reason']}")
                if isinstance(row.get("validation_flags"), str) and row["validation_flags"]:
                    st.write(f"**Validation flags:** {row['validation_flags']}")
                st.write(f"Weight {row['unit_weight_lb']} lb | "
                         f"L {row['unit_length_in']} x W {row['unit_width_in']} x H {row['unit_height_in']} in | "
                         f"{row['monthly_outbound']} units/mo | source: {row['source_file']}")
                if pd.notna(row.get("alt_tier")):
                    st.info(f"On the other side of the line this would be: **{row['alt_tier']}**")
            with b:
                decision = st.selectbox("Decision", ["Approve as suggested",
                                                     f"Override to {row.get('alt_tier')}" if pd.notna(row.get('alt_tier')) else "Override",
                                                     "Reject / needs customer follow-up"],
                                        key=f"d{idx}")
                if "Override" in decision:
                    new_tier = st.selectbox("Tier", TIERS, key=f"t{idx}")
                    reason = st.selectbox("Reason code", REASON_CODES, key=f"r{idx}")
                    note = st.text_input("Note", key=f"n{idx}")
                    if st.button("Log override", key=f"b{idx}"):
                        OVERRIDES.parent.mkdir(parents=True, exist_ok=True)
                        with open(OVERRIDES, "a") as f:
                            f.write(json.dumps({
                                "at": datetime.now(timezone.utc).isoformat(),
                                "thread_id": review["thread_id"],
                                "sku_id": row["sku_id"], "from": row["tier"],
                                "to": new_tier, "reason_code": reason, "note": note,
                                "confidence_was": row["confidence"],
                                "source_file": row["source_file"]}) + "\n")
                        st.success("Override logged as training signal.")

    st.divider()

    # ---- bulk approval for clean records: resumes the graph thread ----
    st.subheader("Clean records")
    clean = df[df["review_status"] == "AUTO-OK PENDING APPROVAL"]
    st.dataframe(clean[["sku_id", "description", "tier", "velocity_band",
                        "handling_group", "confidence", "source_file"]],
                 use_container_width=True, height=260)
    reviewer = st.text_input("Reviewer name (required to submit)")
    if st.button(f"Approve and submit {len(clean)} clean records", type="primary",
                 disabled=not reviewer):
        result = resume_with_decision(app, cfg,
                                      {"approved": True, "reviewer": reviewer})
        n = result.get("submitted_count", 0)
        st.success(f"Resumed thread {review['thread_id']}. Submit node wrote "
                   f"{n} records with reviewer and timestamp -> submitted.csv")
        st.caption("This thread is now terminal in the ledger. In production "
                   "the submit node calls the downstream API; the full run "
                   "stays reconstructable from checkpoints.")


if __name__ == "__main__":
    main()
