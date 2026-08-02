"""Severity classification for proposed changes. Plain testable functions.

Severity controls HOW a change can be approved, never WHETHER approval
happens. Everything here routes to a human; the only question is whether a
change may be approved as part of a group or has to be looked at on its own.

Rules, from docs/record_store_spec.md:
  LOW         physical measurement inside tolerance, bulk-approvable
  INDIVIDUAL  monetary at any size, physical outside tolerance, anything that
              flips the size tier or handling group, and any field class not
              explicitly given a tolerance

The monetary rule is dormant: the canonical schema has no monetary field, so
config/tolerances.yaml ships with an empty monetary class. The rule is kept
alive by test rather than by comment, so it cannot rot while unused.
"""
from pathlib import Path

import yaml

ROOT = Path(__file__).parent
DEFAULT_CONFIG = ROOT / "config" / "tolerances.yaml"

LOW = "LOW"
INDIVIDUAL = "INDIVIDUAL"
UNCLASSIFIED = "unclassified"

_CACHE = {}


def load_config(path=DEFAULT_CONFIG):
    """Load and cache tolerance config. Config is read, never written."""
    key = str(path)
    if key not in _CACHE:
        _CACHE[key] = yaml.safe_load(Path(path).read_text())
    return _CACHE[key]


def config_version(cfg=None):
    """Recorded on every event approved under this config, so a past decision
    can be read back against the rule that justified it."""
    return (cfg or load_config()).get("version")


def field_class(field, cfg=None):
    cfg = cfg or load_config()
    for name, members in (cfg.get("field_classes") or {}).items():
        if field in (members or []):
            return name
    return UNCLASSIFIED


def tolerance_for(field, cfg=None):
    """Return (relative, absolute) bounds for a field."""
    cfg = cfg or load_config()
    tol = cfg.get("tolerance") or {}
    absolute = tol.get("absolute") or {}
    return tol.get("relative", 0.0), absolute.get(field, absolute.get("default", 0.0))


def within_tolerance(field, current, proposed, cfg=None):
    """True when the delta is inside the relative OR absolute bound.

    Non-numeric or missing values are never within tolerance: an unmeasurable
    delta is not a small delta.
    """
    try:
        cur, new = float(current), float(proposed)
    except (TypeError, ValueError):
        return False
    relative, absolute = tolerance_for(field, cfg)
    delta = abs(new - cur)
    return delta <= max(absolute, abs(cur) * relative)


def classify_change(field, current, proposed, cfg=None, tier_changed=False):
    """Classify one proposed change.

    Returns {severity, bulk_approvable, field_class, reasons}. Reasons are
    additive so a card can show every reason a change needs individual review,
    not just the first one found.
    """
    cfg = cfg or load_config()
    cls = field_class(field, cfg)
    mode = (cfg.get("severity_by_class") or {}).get(cls, "individual")
    reasons = []

    if tier_changed:
        reasons.append("tier_flip")
    if cls == "monetary":
        reasons.append("monetary_zero_tolerance")
    if mode == "tolerance":
        if not within_tolerance(field, current, proposed, cfg):
            reasons.append("outside_tolerance")
    elif cls != "monetary":
        reasons.append(f"class_{cls}_requires_individual")

    severity = LOW if not reasons else INDIVIDUAL
    return {
        "severity": severity,
        "bulk_approvable": severity == LOW,
        "field_class": cls,
        "reasons": reasons,
        "tolerance_config_version": config_version(cfg),
    }


def group_for_review(changes, cfg=None):
    """Split classified changes into the bulk-approvable group and the ones
    needing their own card. Conflicts never appear here: they are their own
    card type and are resolved by choosing, not by approving a delta.
    """
    cfg = cfg or load_config()
    bulk, individual = [], []
    for change in changes:
        verdict = classify_change(
            change["field"], change.get("current"), change.get("proposed"),
            cfg, tier_changed=change.get("tier_changed", False))
        entry = {**change, **verdict}
        (bulk if entry["bulk_approvable"] else individual).append(entry)
    return {"bulk": bulk, "individual": individual,
            "tolerance_config_version": config_version(cfg)}
