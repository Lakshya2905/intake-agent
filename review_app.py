"""Human review interface. Run with:  streamlit run review_app.py
The only path from staged to submitted. Shows classification, confidence, and
the reason for every flag. Overrides require a reason code and are logged as
training signal (stage 9, Learn).
"""
import json
from datetime import datetime, timezone
from pathlib import Path
import pandas as pd
import streamlit as st

ROOT = Path(__file__).parent
STAGED = ROOT / "data" / "staged" / "staged_review.csv"
SUBMITTED = ROOT / "data" / "staged" / "submitted.csv"
OVERRIDES = ROOT / "data" / "staged" / "override_log.jsonl"

TIERS = ["Small Standard", "Large Standard", "Heavy Standard",
         "Small Bulky", "Large Bulky", "Extra-Large"]
REASON_CODES = ["measurement corrected at dock", "source data wrong",
                "customer confirmed spec", "rounding, trust source",
                "packaging changes effective tier", "other (note below)"]

st.set_page_config(page_title="Intake Review", layout="wide")
st.title("Document Intake Agent: Human Review")
st.caption("Nothing reaches downstream systems without approval on this screen. v1 runs at 100% review.")

if not STAGED.exists():
    st.error("No staged file. Run pipeline.py first.")
    st.stop()

df = pd.read_csv(STAGED)

# ---- summary bar ----
c1, c2, c3, c4 = st.columns(4)
c1.metric("Staged records", len(df))
c2.metric("Needs review", int((df["review_status"] == "NEEDS REVIEW").sum()))
c3.metric("Blocked", int(df["blocked"].sum()))
c4.metric("Clean, pending approval", int((df["review_status"] == "AUTO-OK PENDING APPROVAL").sum()))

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
                    with open(OVERRIDES, "a") as f:
                        f.write(json.dumps({
                            "at": datetime.now(timezone.utc).isoformat(),
                            "sku_id": row["sku_id"], "from": row["tier"],
                            "to": new_tier, "reason_code": reason, "note": note,
                            "confidence_was": row["confidence"],
                            "source_file": row["source_file"]}) + "\n")
                    st.success("Override logged as training signal.")

st.divider()

# ---- bulk approval for clean records ----
st.subheader("Clean records")
clean = df[df["review_status"] == "AUTO-OK PENDING APPROVAL"]
st.dataframe(clean[["sku_id", "description", "tier", "velocity_band",
                    "handling_group", "confidence", "source_file"]],
             use_container_width=True, height=260)
reviewer = st.text_input("Reviewer name (required to submit)")
if st.button(f"Approve and submit {len(clean)} clean records", type="primary",
             disabled=not reviewer):
    out = clean.copy()
    out["approved_by"] = reviewer
    out["approved_at"] = datetime.now(timezone.utc).isoformat()
    header = not SUBMITTED.exists()
    out.to_csv(SUBMITTED, mode="a", index=False, header=header)
    st.success(f"Submitted {len(out)} records with audit trail -> {SUBMITTED.name}")
    st.caption("In production this step calls the downstream API. Confirm-and-log runs after.")
