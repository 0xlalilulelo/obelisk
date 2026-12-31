"""Deterministic program builders: athlete baseline + goals -> a base cycle plan.

The agent chooses the program model and its parameters; these builders assemble a
coach-quality skeleton with every number sourced from the athlete's own data and
``obelisk_api.tools.deterministic``. The agent then explains, cites, and adapts it.

Each program model lives in its own module; this module is the stable import path.
"""

from __future__ import annotations

from obelisk_api.services.plan_common import (
    EQUIPMENT_TIERS,
    RESTRICTIONS,
    apply_restrictions,
    infer_restrictions,
    merge_restrictions,
    normalize_equipment,
    validate_restrictions,
)
from obelisk_api.services.plan_endurance import build_endurance_block_plan
from obelisk_api.services.plan_hybrid import DISPLAY_NAMES, TM_INCREMENT, build_default_plan
from obelisk_api.services.plan_novice import build_linear_novice_plan

__all__ = [
    "DISPLAY_NAMES",
    "EQUIPMENT_TIERS",
    "RESTRICTIONS",
    "TM_INCREMENT",
    "apply_restrictions",
    "build_default_plan",
    "build_endurance_block_plan",
    "build_linear_novice_plan",
    "infer_restrictions",
    "merge_restrictions",
    "normalize_equipment",
    "validate_restrictions",
]
