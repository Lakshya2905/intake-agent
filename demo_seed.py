"""Synthetic fixtures for the public demo instance.

Not used by the ship gate, the eval sets, or anything in production. This
exists so a visitor lands on a dashboard that already shows the machinery
working, rather than an empty queue with nothing to look at.

Deliberately independent of the frozen eval sets. Pointing the demo at
eval/v2/ would have been free, but it would make a frozen artifact serve two
masters: a future eval version bump would silently change what visitors see.

What a seeded session contains:
  approvals view   one batch parked at the review gate, with a blocked row
                   and a near-boundary row in it
  flags queue      one bulk-approvable group card (5 within-tolerance weight
                   changes), individual cards including one genuinely outside
                   tolerance, and two conflict cards where two files disagree
                   about one SKU. Fields the refresh restates unchanged are
                   corroboration and do not appear.
  change history   approved values with their approver, plus a human tier
                   override whose author differs from its approver
  unit assumptions one grouped confirmation where every reading of a bare WGT
                   column lands the same tier, and one straddler where the
                   unit decides the tier and both readings are shown

The unit assumption cards matter most here. Flagging what the system does not
know is its most distinctive behaviour and it was invisible in the demo,
because every other fixture states its units.
"""
from pathlib import Path

import pandas as pd

import config
import record_store as rs
from graph import run_graph

HEADERS = ["Item Code", "Material Description", "Net Weight (lb)",
           "Length (in)", "Width (in)", "Height (in)", "Monthly Demand"]

# A source that states no weight unit. Dimensions still state theirs, so the
# weight is the only thing in doubt and the cards stay legible.
BARE_HEADERS = ["MATERIAL", "PROD_DESC", "WGT",
                "Length (in)", "Width (in)", "Height (in)", "Monthly Demand"]

DIMS = (12.0, 6.0, 4.0)

# Baseline, approved before the refresh arrives, so the refresh reads as a set
# of PROPOSED CHANGES rather than first-time observations.
BASELINE = [
    ("SKU-1001", "Delta Gasket 12", 10.0, 320),
    ("SKU-1002", "Atlas Rotor 4", 12.0, 780),
    ("SKU-1003", "Nova Casing 9", 15.0, 1500),
    ("SKU-1004", "Core Spool 22", 18.0, 240),
    ("SKU-1005", "Apex Clip 3", 25.0, 4100),
    ("SKU-1006", "Zen Duct 41", 30.0, 95),
    ("SKU-1008", "Iron Rail 8", 90.0, 610),
]

# The refresh. Deltas chosen against the tolerance in config/tolerances.yaml:
# within tolerance is 2 percent or 0.1 lb, whichever is larger.
REFRESH_A = [
    ("SKU-1001", "Delta Gasket 12", 10.10, 330),   # +1.0%, within
    ("SKU-1002", "Atlas Rotor 4", 12.12, 800),     # +1.0%, within
    ("SKU-1003", "Nova Casing 9", 15.15, 1520),    # +1.0%, within
    ("SKU-1004", "Core Spool 22", 18.18, 250),     # +1.0%, within
    ("SKU-1005", "Apex Clip 3", 25.25, 4200),      # +1.0%, within
    ("SKU-1006", "Zen Duct 41", 45.00, 95),        # +50%, individual review
    ("SKU-1008", "Iron Rail 8", 90.50, 610),       # disagrees with file B
    ("SKU-1011", "Vero Hub 17", 19.60, 880),       # disagrees with file B
    ("SKU-1012", "Sol Plate 5", 19.90, 460),       # near the 20 lb line
    ("SKU-1013", "Nova Lens 31", None, 150),       # no weight: blocks
]

# A second source in the same batch, disagreeing about two SKUs. One pair
# straddles the 20 lb tier line, so resolving it actually changes the answer.
REFRESH_B = [
    ("SKU-1008", "Iron Rail 8", 95.00, 610),
    ("SKU-1011", "Vero Hub 17", 20.40, 880),
]

# A third source in the same batch whose weight column is a bare WGT. Read as
# pounds or as kilograms, the first four land the same tier, so they collapse
# into ONE grouped confirmation. The last one straddles the 20lb line: as lb it
# is Large Standard, as kg it is Heavy Standard, so it is elevated to its own
# card with both readings shown and neither preselected.
BARE_UNITS = [
    ("SKU-2001", "Halo Bracket 2", 2.00, 210),   # kg reading 4.41lb, same tier
    ("SKU-2002", "Halo Bracket 5", 2.50, 240),   # kg reading 5.51lb, same tier
    ("SKU-2003", "Halo Bracket 9", 3.00, 270),   # kg reading 6.61lb, same tier
    ("SKU-2004", "Halo Bracket 12", 3.50, 300),  # kg reading 7.72lb, same tier
    ("SKU-2005", "Halo Bracket 40", 9.50, 330),  # kg reading 20.94lb: TIER FLIP
]


def _frame(rows, headers=None):
    headers = headers or HEADERS
    return pd.DataFrame([{
        headers[0]: sku, headers[1]: desc,
        headers[2]: "" if weight is None else weight,
        headers[3]: DIMS[0], headers[4]: DIMS[1], headers[5]: DIMS[2],
        headers[6]: monthly,
    } for sku, desc, weight, monthly in rows])


def write_fixtures(root):
    """Write the two batches as CSV files. Returns their directories."""
    root = Path(root)
    baseline = root / "batch_baseline"
    refresh = root / "batch_refresh"
    baseline.mkdir(parents=True, exist_ok=True)
    refresh.mkdir(parents=True, exist_ok=True)
    _frame(BASELINE).to_csv(baseline / "demo_vendor_june.csv", index=False)
    _frame(REFRESH_A).to_csv(refresh / "demo_vendor_july.csv", index=False)
    _frame(REFRESH_B).to_csv(refresh / "demo_wms_july.csv", index=False)
    _frame(BARE_UNITS, BARE_HEADERS).to_csv(
        refresh / "demo_wms_no_units.csv", index=False)
    return baseline, refresh


def seed(root, store_path, ledger_path):
    """Build a populated sandbox. Returns a summary for the caller to show.

    Every write goes through the same functions the real app uses. Nothing
    here reaches into the store behind their backs, so what a visitor sees is
    the actual behaviour and not a staged screenshot.
    """
    root = Path(root)
    baseline_dir, refresh_dir = write_fixtures(root)
    staged = root / "staged"

    with config.open_checkpointer(sqlite_path=ledger_path) as ckpt:
        # 1. baseline batch, approved and closed out
        run_graph(baseline_dir, staged, thread_id="demo-baseline",
                  auto_approve={"approved": True, "reviewer": "demo-seed"},
                  checkpointer=ckpt, record_store_path=store_path)

        conn = rs.open_store(store_path)
        try:
            # approve the baseline observations so the refresh reads as
            # proposed CHANGES rather than first-time values
            ids = [r["id"] for r in conn.execute(
                "SELECT id FROM observations WHERE batch_id = 'demo-baseline'")]
            rs.bulk_approve(conn, ids, "priya", scope="demo baseline load",
                            batch_id="demo-baseline",
                            tolerance_config_version=1)

            # a human tier override: authored by one person, approved by
            # another, so change history shows the two as separate facts
            override = rs.record_observation(
                conn, "SKU-1003", rs.TIER_FIELD, "Heavy Standard",
                "review_app", "demo-baseline",
                effective_at="2026-06-30T00:00:00+00:00",
                effective_at_source=rs.DECLARED, kind=rs.KIND_HUMAN,
                basis={f: v for f, v in zip(rs.BASIS_FIELDS,
                                            (15.0,) + DIMS)},
                declared_by="alice")
            rs.approve_change(conn, override, "bob", "customer confirmed spec")
        finally:
            conn.close()

        # 2. refresh batch, left PARKED at the review gate
        run_graph(refresh_dir, staged, thread_id="demo-refresh",
                  auto_approve=None, checkpointer=ckpt,
                  record_store_path=store_path)

    conn = rs.open_store(store_path)
    try:
        import review_queue as rq
        queue = rq.flag_queue(conn)
        return {
            "bulk_groups": len(queue["groups"]),
            "bulk_members": sum(g["bulk_count"] for g in queue["groups"]),
            "individual": len(queue["individual"]),
            "conflicts": len(queue["conflicts"]),
        }
    finally:
        conn.close()
