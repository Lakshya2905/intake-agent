"""Unit ambiguity configuration loader. Plain functions, no decisions yet.

Slice 1 of docs/unit_ambiguity_spec.md covers DETECTION only: whether a
column's unit was stated or assumed. Nothing routes on that yet, and nothing
here caps a confidence or picks a reading. Those are later slices, and their
values live in config/units.yaml so the shape can be reviewed first.
"""
from pathlib import Path

import yaml

ROOT = Path(__file__).parent
DEFAULT_CONFIG = ROOT / "config" / "units.yaml"

_CACHE = {}


def load_config(path=DEFAULT_CONFIG):
    key = str(path)
    if key not in _CACHE:
        _CACHE[key] = yaml.safe_load(Path(path).read_text())
    return _CACHE[key]


def config_version(cfg=None):
    return (cfg or load_config()).get("version")


def confidence_cap(unit_source, cfg=None):
    """The ceiling for a given unit provenance, or None for uncapped.

    An unknown provenance caps at the strictest value rather than passing
    through: a provenance nobody has classified is not evidence of knowledge.
    """
    caps = (cfg or load_config()).get("confidence_caps") or {}
    if unit_source in caps:
        return caps[unit_source]
    return min((c for c in caps.values() if c is not None), default=None)


def candidate_units(field, cfg=None):
    """Unit readings worth testing for a field, as {unit: multiplier}."""
    return ((cfg or load_config()).get("candidate_units") or {}).get(field, {})
