"""Pipeline runner: Ingest -> Dedupe -> Extract -> Validate -> Classify -> Stage.
Nothing is 'submitted' here; output is a staged review file plus a JSON audit log.
Human review (review_app.py) is the only path to submission. Autonomy is earned,
not assumed.
"""
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
import pandas as pd
import record_store as rs
import review_queue
import units
from extractor import extract
from classifier import validate, classify

ROOT = Path(__file__).parent
INCOMING = ROOT / "data" / "incoming"
STAGED = ROOT / "data" / "staged"
STAGED.mkdir(parents=True, exist_ok=True)


def file_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def read_any(path):
    if path.suffix.lower() in (".xlsx", ".xls"):
        return pd.read_excel(path)
    return pd.read_csv(path)


def run(boundary_margin=0.05, incoming=INCOMING, staged=STAGED,
        record_store_path=None, batch_id=None):
    staged = Path(staged)
    staged.mkdir(parents=True, exist_ok=True)
    log = {"run_at": datetime.now(timezone.utc).isoformat(),
           "boundary_margin": boundary_margin, "files": [], "exceptions": []}
    seen_hashes = {}
    frames = []
    effective, provenance = {}, {}
    batch_id = batch_id or f"pipeline-{datetime.now(timezone.utc).isoformat()}"

    for path in sorted(Path(incoming).iterdir()):
        entry = {"file": path.name}
        # ---- Dedupe and version ----
        h = file_hash(path)
        if h in seen_hashes:
            entry["action"] = f"DUPLICATE of {seen_hashes[h]} - dropped and logged"
            log["files"].append(entry)
            continue
        seen_hashes[h] = path.name
        entry["sha16"] = h
        # ---- Ingest + Extract (exception lane on failure) ----
        try:
            df = read_any(path)
        except Exception as e:
            log["exceptions"].append({"file": path.name, "reason": str(e),
                                      "action": "parked for human attention"})
            continue
        effective[path.name] = list(rs.file_effective_at(df, path))
        canon, report = extract(df, path.name)
        provenance[path.name] = report
        entry["mapping_report"] = report
        # ---- Validate ----
        canon = validate(canon)
        frames.append(canon)
        entry["action"] = "extracted and validated"
        log["files"].append(entry)

    if not frames:
        print("No processable files.")
        return

    all_rows = pd.concat(frames, ignore_index=True)

    # ---- Merge: record observations, flag conflicts (never resolve them) ----
    # Mirrors the graph's merge node so this runner stays a real comparison.
    conn = rs.open_store(record_store_path or rs.DEFAULT_STORE)
    try:
        records = json.loads(all_rows.to_json(orient="records"))
        log["observations_written"] = rs.record_batch(
            conn, records, batch_id,
            {k: tuple(v) for k, v in effective.items()}, provenance)
        conflicts = rs.detect_conflicts(conn, batch_id)
    finally:
        conn.close()
    all_rows = rs.annotate_conflicts(all_rows, conflicts)
    all_rows = units.annotate_unit_assumptions(
        all_rows, {name: (report or {}).get("field_unit_source")
                   for name, report in provenance.items()})
    log["conflicts"] = {f"{s}|{f}": v for (s, f), v in conflicts.items()}

    # ---- Classify ----
    all_rows, cuts = classify(all_rows, boundary_margin)
    log["velocity_cuts"] = cuts
    # Precedence: a live human tier override outranks the computed tier.
    conn = rs.open_store(record_store_path or rs.DEFAULT_STORE)
    try:
        all_rows = review_queue.apply_tier_precedence(all_rows, conn)
    finally:
        conn.close()

    # ---- Stage ----
    staged_path = staged / "staged_review.csv"
    cols_first = ["review_status", "sku_id", "description", "tier", "velocity_band",
                  "handling_group", "confidence", "near_boundary", "alt_tier",
                  "reason", "validation_flags", "unit_weight_lb", "unit_length_in",
                  "unit_width_in", "unit_height_in", "monthly_outbound", "source_file"]
    ordered = [c for c in cols_first if c in all_rows.columns] + \
              [c for c in all_rows.columns if c not in cols_first]
    all_rows[ordered].to_csv(staged_path, index=False)

    log["staged"] = {
        "path": str(staged_path),
        "records": len(all_rows),
        "needs_review": int((all_rows["review_status"] == "NEEDS REVIEW").sum()),
        "blocked": int(all_rows["blocked"].sum()),
        "auto_ok_pending_approval": int((all_rows["review_status"] == "AUTO-OK PENDING APPROVAL").sum()),
    }
    (staged / "run_log.json").write_text(json.dumps(log, indent=2, default=str))

    # console summary
    s = log["staged"]
    print(f"Staged {s['records']} records -> {staged_path.name}")
    print(f"  needs review (boundary/flags): {s['needs_review']}")
    print(f"  blocked (missing required):    {s['blocked']}")
    print(f"  clean, pending approval:       {s['auto_ok_pending_approval']}")
    print(f"Duplicates dropped: {sum(1 for f in log['files'] if 'DUPLICATE' in str(f.get('action', '')))}")
    print("Handling groups:")
    print(all_rows["handling_group"].value_counts().to_string())
    return all_rows, log


if __name__ == "__main__":
    run()
