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

import demo
import record_store as rs
import review_queue as rq
import severity
import units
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

def open_ledger_app(ledger_path=None):
    """Bind a compiled graph to the configured checkpointer. Returns the app
    and an ExitStack holding the connection open, so the caller controls its
    lifetime; Streamlit keeps it for the life of the session.

    ledger_path overrides the configured location, which the demo uses to give
    each browser session its own sandbox inside one container."""
    stack = ExitStack()
    saver = stack.enter_context(open_checkpointer(sqlite_path=ledger_path))
    return build_graph(saver), stack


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

def view_flags_queue(conn):
    """View 1. Open proposed changes, grouped so a clean refresh is one card."""
    st.subheader("Flags queue")
    queue = rq.flag_queue(conn)
    st.caption(f"tolerance config version {queue['tolerance_config_version']} "
               f"({severity.DEFAULT_CONFIG.name})")

    if not (queue["groups"] or queue["individual"] or queue["conflicts"]):
        st.info("No open proposed changes. A change appears here only when it "
                "targets a field that already has an approved value.")
        return

    # ---- group cards: the 800-field clean refresh, one act ----
    for i, card in enumerate(queue["groups"]):
        if not card["bulk_count"]:
            continue
        with st.container(border=True):
            st.markdown(f"**{card['source_file']}**  ·  batch `{card['batch_id']}`")
            st.write(f"{card['bulk_count'] + card['individual_count']} proposed "
                     f"changes across {card['sku_count']} SKUs")
            a, b, c = st.columns(3)
            a.metric("within tolerance", card["bulk_count"], help="bulk-approvable")
            b.metric("individual", card["individual_count"])
            c.metric("monetary", card["monetary_count"])
            with st.expander(f"show all {card['bulk_count']}"):
                st.dataframe(pd.DataFrame(card["bulk_members"])[
                    ["sku_id", "field", "current", "proposed", "source_file"]],
                    width="stretch", height=240)
            reviewer = st.text_input("Reviewer name", key=f"gr{i}",
                                     value=demo.default_reviewer())
            reason = st.text_input("Reason (optional for within-tolerance)",
                                   key=f"gx{i}")
            if st.button(f"Approve all {card['bulk_count']}", type="primary",
                         key=f"gb{i}", disabled=not reviewer):
                act = rs.bulk_approve(
                    conn, [m["id"] for m in card["bulk_members"]], reviewer,
                    reason_code=reason or None,
                    scope=rq.group_label(card), batch_id=card["batch_id"],
                    tolerance_config_version=card["tolerance_config_version"])
                st.success(f"Act #{act} logged: one bulk approval covering "
                           f"{card['bulk_count']} members.")

    # ---- individual cards ----
    if queue["individual"]:
        st.markdown(f"### Individual review ({len(queue['individual'])})")
    for i, change in enumerate(queue["individual"]):
        with st.expander(f"{change['sku_id']}  ·  {change['field']}  ·  "
                         f"{', '.join(change['reasons'])}"):
            st.write(f"**current** {change['current']}  "
                     f"({change['current_source_file']}, eff "
                     f"{change['current_effective_at']}, approved by "
                     f"{change['current_approved_by']})")
            st.write(f"**proposed** {change['proposed']}  "
                     f"({change['source_file']}, eff {change['effective_at']}, "
                     f"{change['effective_at_source']})")
            if change["tier_changed"]:
                st.warning(f"TIER FLIP: {change['tier_before']} -> "
                           f"{change['tier_after']}")
            elif change["tier_unknown"]:
                st.info("Tier impact unknown: this SKU has no complete set of "
                        "measurements yet.")
            rev = st.text_input("Reviewer", key=f"ir{i}",
                                value=demo.default_reviewer())
            rsn = st.selectbox("Reason code", REASON_CODES, key=f"is{i}")
            ok, no = st.columns(2)
            if ok.button("Approve", key=f"ia{i}", disabled=not rev):
                act = rs.record_act(conn, "approve", rev, 1, rsn,
                                    f"{change['sku_id']}.{change['field']}",
                                    change["batch_id"],
                                    change["tolerance_config_version"])
                rs.approve_change(conn, change["id"], rev, rsn, act,
                                  change["batch_id"],
                                  change["tolerance_config_version"])
                st.success(f"Act #{act}: approved, prior value superseded.")
            if no.button("Reject", key=f"ij{i}", disabled=not rev):
                act = rs.record_act(conn, "reject", rev, 1, rsn,
                                    f"{change['sku_id']}.{change['field']}",
                                    change["batch_id"])
                rs.reject(conn, change["id"], rev, rsn,
                          batch_id=change["batch_id"])
                st.success(f"Act #{act}: rejected. Current value unchanged.")

    # ---- overrides whose evidence moved: back in front of a person ----
    stale = queue.get("stale_overrides") or []
    if stale:
        st.markdown(f"### Overrides needing re-review ({len(stale)})")
    for i, ovr in enumerate(stale):
        with st.container(border=True):
            st.markdown(f"**{ovr['sku_id']}**  ·  tier override **{ovr['value']}**")
            st.warning(ovr.get("invalidation_note") or
                       "the measurements this was decided against have changed")
            st.caption(f"decided against basis: {ovr.get('basis')}")
            rev = st.text_input("Reviewer", key=f"sr{i}",
                                value=demo.default_reviewer())
            rsn = st.selectbox("Reason code", REASON_CODES, key=f"ss{i}")
            keep, drop = st.columns(2)
            if keep.button("Reaffirm override", key=f"sk{i}", disabled=not rev):
                act = rs.record_act(conn, "approve", rev, 1, rsn,
                                    f"reaffirmed tier override {ovr['sku_id']}",
                                    ovr.get("batch_id"))
                rs.approve_change(conn, ovr["id"], rev, rsn, act)
                st.success(f"Act #{act}: override reaffirmed against the new basis.")
            if drop.button("Withdraw override", key=f"sd{i}", disabled=not rev):
                act = rs.record_act(conn, "reject", rev, 1, rsn,
                                    f"withdrew tier override {ovr['sku_id']}",
                                    ovr.get("batch_id"))
                rs.reject(conn, ovr["id"], rev, rsn)
                st.success(f"Act #{act}: withdrawn. The computed tier governs "
                           f"again.")

    # ---- conflict cards: one per SKU-field, never one per file pair ----
    if queue["conflicts"]:
        st.markdown(f"### Conflicts ({len(queue['conflicts'])})")
    for i, conflict in enumerate(queue["conflicts"]):
        with st.container(border=True):
            st.markdown(f"**{conflict['sku_id']}**  ·  {conflict['field']}  ·  "
                        f"{len(conflict['members'])} sources disagree")
            for m in conflict["members"]:
                st.write(f"- **{m['value']}**  ({m['source_file']}, eff "
                         f"{m['effective_at']}, {m['effective_at_source']})")
            st.caption("No value is preselected. Choosing is the decision.")
            rev = st.text_input("Reviewer", key=f"cr{i}",
                                value=demo.default_reviewer())
            rsn = st.selectbox("Reason code", REASON_CODES, key=f"cs{i}")
            cols = st.columns(len(conflict["members"]))
            for j, m in enumerate(conflict["members"]):
                if cols[j].button(f"Accept {m['value']}", key=f"cb{i}_{j}",
                                  disabled=not rev):
                    others = [o["id"] for o in conflict["members"]
                              if o["id"] != m["id"]]
                    act = rs.resolve_conflict(conn, m["id"], others, rev, rsn)
                    st.success(f"Act #{act}: {m['value']} approved, "
                               f"{len(others)} rejected under the same act.")


def _render_timeline(rows):
    for row in rows:
        st.markdown(f"**{row['value']}**  ·  {row['sku_id']} · {row['field']}"
                    f"  ·  eff {row['effective_at']} ({row['effective_at_source']})")
        a, b = st.columns(2)
        a.caption(f"**origin** · {row['origin_type']}  \n{row['origin']}"
                  + (f"  \n{row['origin_detail']}" if row.get("origin_detail") else ""))
        b.caption(f"**decision** · {row['current_status'].upper()}  \n{row['decision']}")
        st.divider()


def view_change_history(conn):
    """View 2. Read-only. Superseded values stay visible forever, and every
    entry says where it came from and who decided it."""
    st.subheader("Change history")
    people = rq.known_people(conn)
    sources = rq.known_source_files(conn)
    if not sources:
        st.info("No observations recorded yet. Run a batch to populate the store.")
        return

    mode = st.radio("Browse by", ["SKU and field", "Person", "Source file"],
                    horizontal=True)

    if mode == "Person":
        who = st.selectbox("Reviewer", people or ["(nobody has decided anything yet)"])
        if people:
            rows = rq.attributed_entries(conn, person=who)
            st.caption(f"{len(rows)} entries {who} approved, acted on, or last "
                       f"decided")
            _render_timeline(rows)
        return

    if mode == "Source file":
        src = st.selectbox("Source file", sources)
        rows = rq.attributed_entries(conn, source_file=src)
        st.caption(f"{len(rows)} entries that came from {src}")
        _render_timeline(rows)
        return

    skus = [r["sku_id"] for r in conn.execute(
        "SELECT DISTINCT sku_id FROM observations ORDER BY sku_id LIMIT 500")]
    sku = st.selectbox("SKU", skus)
    fields = [r["field"] for r in conn.execute(
        "SELECT DISTINCT field FROM observations WHERE sku_id = ? ORDER BY field",
        (sku,))]
    field = st.selectbox("Field", fields)
    _render_timeline(rq.attributed_history(conn, sku, field))


def main():
    st.set_page_config(page_title="Intake Review", layout="wide")
    st.title("Document Intake Agent: Human Review")
    st.caption("Nothing reaches downstream systems without approval on this "
               "screen. v1 runs at 100% review. Approving resumes the graph "
               "thread that raised the review interrupt.")

    demo.banner(st)
    ledger_path = None
    if demo.is_demo():
        store_path, ledger_path = demo.session_sandbox(st)
        conn = rs.open_store(store_path)
    else:
        st.caption(describe())
        conn = rs.open_store()
        rs.freeze_legacy_override_log(OVERRIDES)
    flags_tab, history_tab, approvals_tab = st.tabs(
        ["Flags queue", "Change history", "Approvals"])
    with flags_tab:
        view_flags_queue(conn)
    with history_tab:
        view_change_history(conn)
    with approvals_tab:
        if not demo.is_demo():
            rs.export_override_log(conn, OVERRIDES)
        view_approvals(conn, ledger_path)


def view_approvals(conn, ledger_path=None):
    """View 3. The existing batch flow for first-time records, unchanged in
    spirit: approval resumes the graph thread."""
    app, _ledger = open_ledger_app(ledger_path)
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
                    reviewer_name = st.text_input("Reviewer", key=f"rv{idx}",
                                                  value=demo.default_reviewer())
                    if st.button("Log override", key=f"b{idx}"):
                        # A reviewer asserting a tier is a human-sourced
                        # observation, so it goes through the same append-only
                        # path as everything else rather than to a side file.
                        basis = {f: row.get(f) for f in rs.BASIS_FIELDS}
                        oid = rs.record_observation(
                            conn, sku_id=row["sku_id"], field="tier",
                            value=new_tier, source_file="review_app",
                            batch_id=review["thread_id"],
                            effective_at=datetime.now(timezone.utc).isoformat(),
                            effective_at_source=rs.DECLARED,
                            confidence=row.get("confidence"),
                            kind=rs.KIND_HUMAN, basis=basis,
                            declared_by=reviewer_name or None)
                        act = rs.record_act(
                            conn, "approve", reviewer_name or "unknown", 1,
                            reason, f"tier override {row['tier']} -> {new_tier}",
                            review["thread_id"])
                        rs.approve_change(conn, oid, reviewer_name or "unknown",
                                          reason, act, review["thread_id"])
                        st.success(f"Act #{act}: override recorded as training "
                                   f"signal in the store.")

    st.divider()

    # ---- unit ambiguity: assumptions routed by consequence ----
    cards = units.ambiguity_cards(review["records"])
    if cards["groups"] or cards["individual"]:
        st.subheader(f"Unit assumptions "
                     f"({len(cards['groups'])} to confirm, "
                     f"{len(cards['individual'])} needing a decision)")

    for i, card in enumerate(cards["groups"]):
        with st.container(border=True):
            st.markdown(f"**{units.group_label(card)}**")
            st.caption("Every candidate reading lands the same tier, so the "
                       "outcome does not depend on the unit. Confirming states "
                       "the assumption rather than changing an answer.")
            st.write("tier under each reading: "
                     + ", ".join(f"{k} -> {v}" for k, v in card["tiers"].items()))
            with st.expander(f"show all {card['count']}"):
                st.dataframe(pd.DataFrame(card["members"])[
                    ["sku_id", "source_file", "tier"]], width="stretch",
                    height=200)
            rev = st.text_input("Reviewer", key=f"ug{i}",
                                value=demo.default_reviewer())
            chosen = st.selectbox(
                "Unit actually used by this source",
                list(units.candidate_units(card["assumed_fields"][0])),
                key=f"uu{i}")
            if st.button(f"Confirm for all {card['count']}", key=f"ub{i}",
                         disabled=not rev):
                act = rs.record_act(
                    conn, "approve", rev, card["count"],
                    reason_code=f"unit confirmed: {chosen}",
                    scope=f"unit:{card['source_file']}:"
                          f"{','.join(card['assumed_fields'])}={chosen}",
                    batch_id=review["thread_id"])
                st.success(f"Act #{act}: {chosen} confirmed for "
                           f"{card['count']} records from "
                           f"{card['source_file']}.")

    for i, card in enumerate(cards["individual"]):
        with st.container(border=True):
            st.markdown(f"**{card['sku_id']}**  ·  {card['source_file']}  ·  "
                        f"THE UNIT DECIDES THE TIER")
            for label, tier in card["tiers"].items():
                st.write(f"- as {label}: **{tier}**")
            st.caption("No reading is preselected. Picking one is the decision, "
                       "and it is never made automatically.")
            rev = st.text_input("Reviewer", key=f"ir_u{i}",
                                value=demo.default_reviewer())
            rsn = st.selectbox("Reason code", REASON_CODES, key=f"is_u{i}")
            cols = st.columns(len(card["tiers"]) + 1)
            for j, label in enumerate(card["tiers"]):
                if cols[j].button(f"It is {label}", key=f"ib{i}_{j}",
                                  disabled=not rev):
                    act = rs.record_act(
                        conn, "approve", rev, 1, reason_code=rsn,
                        scope=f"unit:{card['source_file']}:"
                              f"{','.join(card['assumed_fields'])}={label}",
                        batch_id=review["thread_id"])
                    st.success(f"Act #{act}: {card['sku_id']} recorded as {label}.")
            if cols[-1].button("Needs customer follow-up", key=f"if{i}",
                               disabled=not rev):
                st.warning("Blocked pending customer confirmation. Sometimes "
                           "the only honest answer is asking.")

    st.divider()

    # ---- bulk approval for clean records: resumes the graph thread ----
    st.subheader("Clean records")
    clean = df[df["review_status"] == "AUTO-OK PENDING APPROVAL"]
    st.dataframe(clean[["sku_id", "description", "tier", "velocity_band",
                        "handling_group", "confidence", "source_file"]],
                 width="stretch", height=260)
    reviewer = st.text_input("Reviewer name (required to submit)",
                             value=demo.default_reviewer())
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
