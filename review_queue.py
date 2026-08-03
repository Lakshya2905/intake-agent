"""Building the review queue. Plain testable functions, no Streamlit.

The dashboard renders what this module returns. Grouping, severity and tier
flip detection are decisions, so they live here where they can be tested,
not inside the UI.

A monthly refresh of one vendor file has to arrive as ONE group card with one
bulk-approve act, not 800 rows. That collapsing happens here.
"""
from pathlib import Path

import record_store as rs
import severity
from classifier import classify_tier

DIM_FIELDS = ("unit_weight_lb", "unit_length_in", "unit_width_in",
              "unit_height_in")


def current_field_map(conn, sku_id):
    """Approved current values for one SKU, field to value."""
    return {r["field"]: r["value"]
            for r in rs.current_records(conn, sku_id=sku_id)}


def tier_flip(conn, sku_id, field, proposed_value, current_map=None):
    """Does this change move the SKU across a tier line?

    Returns (current_tier, proposed_tier, changed). When the SKU has no
    complete set of measurements the answer is unknown rather than False:
    claiming no flip on incomplete data would be a defended guess.
    """
    if field not in DIM_FIELDS:
        return (None, None, False)
    values = dict(current_map if current_map is not None
                  else current_field_map(conn, sku_id))
    if any(values.get(f) is None for f in DIM_FIELDS):
        return (None, None, None)
    try:
        before = [float(values[f]) for f in DIM_FIELDS]
        after = dict(zip(DIM_FIELDS, before))
        after[field] = float(proposed_value)
    except (TypeError, ValueError):
        return (None, None, None)
    cur = classify_tier(*before)
    new = classify_tier(*(after[f] for f in DIM_FIELDS))
    return (cur["tier"], new["tier"], cur["tier"] != new["tier"])


# An observation that restates the approved value is CORROBORATION, not a
# change. Two sources agreeing is real information and the observation is kept
# with its full provenance, but it is not something a person has to decide, so
# it never becomes a card.
#
# Equality here is exact, deliberately. Tolerance decides how a change may be
# APPROVED, never whether something is a change at all. Reusing it here would
# silently swallow small real movements. Numeric comparison is used when both
# sides parsed, so "19.60" and "19.6" are recognised as the same measurement
# rather than as a change of formatting.
_SAME_AS_CURRENT = """
    (s.value = c.value
     OR (s.value_num IS NOT NULL AND c.value_num IS NOT NULL
         AND s.value_num = c.value_num))
"""


def proposed_changes(conn, batch_id=None):
    """Proposed observations that would CHANGE a field's approved value.

    A first-time observation is not a change; it goes through batch approval
    in the approvals view. An observation restating the current approved value
    is not a change either; see corroborating_observations.
    """
    sql = f"""
        SELECT s.id, s.sku_id, s.field, s.value, s.source_file, s.batch_id,
               s.effective_at, s.effective_at_source, s.confidence,
               c.value AS current_value, c.id AS current_id,
               c.effective_at AS current_effective_at,
               c.source_file AS current_source_file,
               c.decided_by AS current_approved_by
          FROM observation_status s
          JOIN current_records c
            ON c.sku_id = s.sku_id AND c.field = s.field
         WHERE s.status = 'proposed' AND s.id != c.id
           AND NOT {_SAME_AS_CURRENT}
    """
    params = []
    if batch_id is not None:
        sql += " AND s.batch_id = ?"
        params.append(batch_id)
    return [dict(r) for r in conn.execute(sql + " ORDER BY s.sku_id, s.field",
                                          params)]


def corroborating_observations(conn, sku_id=None, field=None, batch_id=None):
    """Observations that restate the current approved value.

    Kept and queryable rather than discarded: a second source agreeing is
    evidence about the record, and its provenance (which file, which cell,
    which data date) is worth having. It simply is not a decision anyone has
    to make, so it stays out of the queue.
    """
    sql = f"""
        SELECT s.*, c.id AS current_id, c.decided_by AS current_approved_by
          FROM observation_status s
          JOIN current_records c
            ON c.sku_id = s.sku_id AND c.field = s.field
         WHERE s.status = 'proposed' AND s.id != c.id
           AND {_SAME_AS_CURRENT}
    """
    params = []
    for column, value in (("s.sku_id", sku_id), ("s.field", field),
                          ("s.batch_id", batch_id)):
        if value is not None:
            sql += f" AND {column} = ?"
            params.append(value)
    return [dict(r) for r in conn.execute(sql + " ORDER BY s.sku_id, s.field",
                                          params)]


def open_conflicts(conn, batch_id=None):
    """SKU-fields carrying more than one distinct value that is still open.

    One entry per SKU-field regardless of how many sources disagree, so the
    dashboard never renders one card per file pair.
    """
    # Corroboration is excluded here too. An observation restating the
    # approved value would otherwise sit proposed forever and manufacture a
    # conflict against the next genuine change, which is a disagreement
    # between a source and history rather than between two sources.
    open_rows = f"""
          FROM observation_status s
          LEFT JOIN current_records c
            ON c.sku_id = s.sku_id AND c.field = s.field
         WHERE s.status = 'proposed' AND s.value IS NOT NULL
           AND (c.id IS NULL OR NOT {_SAME_AS_CURRENT})
    """
    sql = "SELECT s.sku_id, s.field, COUNT(DISTINCT s.value) AS n" + open_rows
    params = []
    if batch_id is not None:
        sql += " AND s.batch_id = ?"
        params.append(batch_id)
    sql += " GROUP BY s.sku_id, s.field HAVING n > 1"

    out = []
    for row in conn.execute(sql, params).fetchall():
        members = conn.execute(
            "SELECT s.id, s.value, s.source_file, s.effective_at, "
            "s.effective_at_source, s.confidence" + open_rows +
            " AND s.sku_id = ? AND s.field = ? ORDER BY s.value",
            (row["sku_id"], row["field"])).fetchall()
        out.append({"sku_id": row["sku_id"], "field": row["field"],
                    "members": [dict(m) for m in members]})
    return out


def invalidated_overrides(conn):
    """Human tier overrides sent back for re-review because the measurements
    they were decided against changed.

    They are proposed again rather than rejected: a person decided once and a
    person decides again. Nothing here silently persists past its evidence and
    nothing here is thrown away on the machine's own authority.
    """
    sql = """
        SELECT s.*, e.reason_code AS invalidation_reason, e.note AS invalidation_note,
               e.decided_at AS invalidated_at, e.act_id AS invalidating_act
          FROM observation_status s
          JOIN observation_events e ON e.id = s.event_id
         WHERE s.kind = ? AND s.status = ? AND e.reason_code = ?
      ORDER BY s.sku_id
    """
    return [dict(r) for r in conn.execute(
        sql, (rs.KIND_HUMAN, rs.STATUS_PROPOSED, rs.REASON_BASIS_CHANGED))]


def effective_tier(conn, sku_id, computed_tier):
    """Precedence: a live human override outranks the computed tier.

    Invalidated or absent, the computed tier wins. Returns
    (tier, source) where source is human_override or computed.
    """
    override = rs.live_tier_override(conn, sku_id)
    if override and override.get("value"):
        return override["value"], "human_override"
    return computed_tier, "computed"


def apply_tier_precedence(df, conn):
    """Apply the precedence rule across a staged frame.

    Adds tier_source so the staged output says which authority decided, rather
    than presenting a human judgement and a computed one as the same thing.
    """
    if df.empty or "sku_id" not in df.columns:
        return df
    df = df.copy()
    tiers, sources = [], []
    for _, row in df.iterrows():
        tier, source = effective_tier(conn, str(row.get("sku_id")),
                                      row.get("tier"))
        tiers.append(tier)
        sources.append(source)
    df["tier"] = tiers
    df["tier_source"] = sources
    if "handling_group" in df.columns and "velocity_band" in df.columns:
        # handling_group is derived from tier, so it follows the override
        df["handling_group"] = [
            f"{t} / {v}" if t and v else None
            for t, v in zip(df["tier"], df["velocity_band"])]
    return df


def flag_queue(conn, cfg=None, batch_id=None):
    """The flags queue: group cards, individual cards, conflict cards.

    Group cards collapse a clean refresh into one act. Individual cards are
    everything the config says cannot be approved in a group. Conflicts are
    their own card type because they are settled by choosing, not by
    approving a delta.
    """
    cfg = cfg or severity.load_config()
    conflicts = open_conflicts(conn, batch_id)
    conflicted = {(c["sku_id"], c["field"]) for c in conflicts}

    changes, tier_cache = [], {}
    for change in proposed_changes(conn, batch_id):
        if (change["sku_id"], change["field"]) in conflicted:
            continue  # a conflict is not a delta to approve
        if change["sku_id"] not in tier_cache:
            tier_cache[change["sku_id"]] = current_field_map(
                conn, change["sku_id"])
        before, after, flipped = tier_flip(
            conn, change["sku_id"], change["field"], change["value"],
            tier_cache[change["sku_id"]])
        changes.append({**change, "current": change["current_value"],
                        "proposed": change["value"],
                        "tier_before": before, "tier_after": after,
                        "tier_changed": bool(flipped),
                        "tier_unknown": flipped is None})

    split = severity.group_for_review(changes, cfg)

    groups = {}
    for entry in split["bulk"]:
        key = (entry.get("batch_id"), entry.get("source_file"))
        groups.setdefault(key, []).append(entry)

    group_cards = []
    for (bid, source_file), members in sorted(
            groups.items(), key=lambda kv: (str(kv[0][0]), str(kv[0][1]))):
        peers = [e for e in split["individual"]
                 if (e.get("batch_id"), e.get("source_file")) == (bid, source_file)]
        group_cards.append({
            "batch_id": bid,
            "source_file": source_file,
            "bulk_members": members,
            "bulk_count": len(members),
            "individual_count": len(peers),
            "monetary_count": sum(1 for e in peers
                                  if "monetary_zero_tolerance" in e["reasons"]),
            "tier_flip_count": sum(1 for e in peers if "tier_flip" in e["reasons"]),
            "sku_count": len({e["sku_id"] for e in members} |
                             {e["sku_id"] for e in peers}),
            "tolerance_config_version": split["tolerance_config_version"],
        })

    return {"groups": group_cards,
            "individual": split["individual"],
            "conflicts": conflicts,
            "stale_overrides": invalidated_overrides(conn),
            "tolerance_config_version": split["tolerance_config_version"]}


def group_label(card):
    """The one-line summary the spec asks a group card to render."""
    return (f"{card['source_file']}: {card['bulk_count']} fields within "
            f"tolerance (bulk-approve), {card['individual_count']} outside "
            f"tolerance or otherwise individual, "
            f"{card['monetary_count']} monetary")


# Attribution is a projection of what the store already holds. Where it cannot
# be reconstructed, the projection says so rather than leaving a blank that
# reads as "nobody" or substituting a neighbouring fact that happens to fit.
CELL_NOT_CAPTURED = "cell not captured"
AUTHOR_NOT_RECORDED = "author not recorded"

_ATTRIBUTION_SQL = """
    SELECT o.*,
           ap.decided_by  AS approved_by,
           ap.decided_at  AS approved_at,
           ap.reason_code AS approve_reason,
           ap.act_id      AS approve_act_id,
           ap.tolerance_config_version AS approve_config_version,
           a.kind         AS act_kind,
           a.reviewer     AS act_reviewer,
           a.member_count AS act_member_count,
           a.scope        AS act_scope,
           st.status      AS current_status,
           st.decided_by  AS latest_decided_by,
           st.decided_at  AS latest_decided_at,
           st.reason_code AS latest_reason
      FROM observations o
      JOIN observation_status st ON st.id = o.id
      LEFT JOIN observation_events ap ON ap.id = (
           SELECT id FROM observation_events
            WHERE observation_id = o.id AND status = 'approved'
         ORDER BY id DESC LIMIT 1)
      LEFT JOIN approval_acts a ON a.id = ap.act_id
"""


def _attribute(row):
    """Add the display-level origin and decision strings to one row."""
    entry = dict(row)
    if entry.get("kind") == rs.KIND_HUMAN:
        entry["origin_type"] = "human_declared"
        author = entry.get("declared_by")
        entry["origin"] = (f"declared by {author}" if author
                           else f"review UI ({AUTHOR_NOT_RECORDED})")
        entry["origin_detail"] = entry.get("basis")
    else:
        entry["origin_type"] = "source_derived"
        cell = entry.get("source_cell")
        entry["origin"] = (f"{entry.get('source_file')} cell {cell}" if cell
                           else f"{entry.get('source_file')} ({CELL_NOT_CAPTURED})")
        entry["origin_detail"] = entry.get("conversion_applied")

    if entry.get("approved_by"):
        decision = f"{entry['approved_by']} on {entry['approved_at']}"
        if entry.get("approve_reason"):
            decision += f" ({entry['approve_reason']})"
        if entry.get("approve_act_id"):
            decision += f" via act #{entry['approve_act_id']}"
            if entry.get("act_kind") == "bulk_approve":
                decision += (f", bulk of {entry.get('act_member_count')} "
                             f"members, tolerance config v"
                             f"{entry.get('approve_config_version')}")
        entry["decision"] = decision
    else:
        entry["decision"] = f"never approved (currently {entry['current_status']})"
    return entry


def attributed_history(conn, sku_id, field):
    """Timeline for one SKU-field with origin and decision on every entry.

    The decision columns come from the APPROVING event specifically, not from
    the latest one: an entry that was approved and later superseded still
    shows who approved it, which is the question the view exists to answer.
    """
    sql = _ATTRIBUTION_SQL + """
         WHERE o.sku_id = ? AND o.field = ?
      ORDER BY o.effective_at DESC, o.observed_at DESC, o.id DESC"""
    return [_attribute(r) for r in conn.execute(sql, (sku_id, field))]


def attributed_entries(conn, person=None, source_file=None, sku_id=None,
                       limit=500):
    """The same projection across SKUs, filterable.

    person matches whoever approved the entry, whoever the act was logged
    against, or whoever made the most recent decision on it, so one name finds
    everything a reviewer touched rather than only what they approved last.
    """
    where, params = [], []
    if person:
        where.append("(ap.decided_by = ? OR a.reviewer = ? OR st.decided_by = ?)")
        params += [person, person, person]
    if source_file:
        where.append("o.source_file = ?")
        params.append(source_file)
    if sku_id:
        where.append("o.sku_id = ?")
        params.append(sku_id)
    sql = _ATTRIBUTION_SQL
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY o.id DESC LIMIT ?"
    params.append(limit)
    return [_attribute(r) for r in conn.execute(sql, params)]


def known_people(conn):
    """Every person who has decided anything, for the filter selector."""
    rows = conn.execute(
        """SELECT DISTINCT decided_by AS who FROM observation_events
            WHERE decided_by IS NOT NULL
            UNION
           SELECT DISTINCT reviewer FROM approval_acts""").fetchall()
    return sorted(r["who"] for r in rows if r["who"])


def known_source_files(conn):
    rows = conn.execute(
        "SELECT DISTINCT source_file AS f FROM observations "
        "WHERE source_file IS NOT NULL ORDER BY 1").fetchall()
    return [r["f"] for r in rows]


def change_history(conn, sku_id, field):
    """Timeline for one SKU-field, newest data date first, with the act behind
    each decision so 'why did this stop being current' is answerable."""
    return [dict(r) for r in rs.field_history(conn, sku_id, field)]
