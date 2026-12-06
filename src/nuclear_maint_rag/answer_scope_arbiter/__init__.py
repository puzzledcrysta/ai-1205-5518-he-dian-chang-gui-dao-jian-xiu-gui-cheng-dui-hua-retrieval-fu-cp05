"""Answer-scope arbitration subpackage."""

from .arbiter import arbitrate_answer_scope, equipment_system_key
from .contracts import AnswerScope, SafetyNotice, ScopeDecision
from .phase_guard import apply_phase_guard, is_phase_compatible

__all__ = [
    "AnswerScope",
    "SafetyNotice",
    "ScopeDecision",
    "apply_phase_guard",
    "arbitrate_answer_scope",
    "equipment_system_key",
    "is_phase_compatible",
]
