"""Alfred orchestrator core package (Etap 0: safety, egress, persons, local LLM client)."""

from .egress import EgressBlockedError, EgressGuard, EgressRecord, sanitize_untrusted, wrap_untrusted_data
from .persons import PersonProfile, PersonRegistry, default_household_registry
from .safety import REFUSAL_TEXT, SafetyPolicy, SecurityViolationError

__all__ = [
    "EgressBlockedError",
    "EgressGuard",
    "EgressRecord",
    "PersonProfile",
    "PersonRegistry",
    "REFUSAL_TEXT",
    "SafetyPolicy",
    "SecurityViolationError",
    "default_household_registry",
    "sanitize_untrusted",
    "wrap_untrusted_data",
]
