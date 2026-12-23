"""Alfred orchestrator core package (Etap 0: safety, egress, persons, privacy, storage, LLM client)."""

from .apartment import ALLOWED_HA_ENTITIES, APARTMENT_ZONES, ZoneConfig, build_default_safety_policy
from .egress import EgressBlockedError, EgressGuard, EgressRecord, sanitize_untrusted, wrap_untrusted_data
from .llm_client import GEMMA_SKILLS, LocalLLMClient
from .persons import PersonProfile, PersonRegistry, default_household_registry
from .privacy import (
    CallSignals,
    HouseMode,
    L3Fact,
    PresentPerson,
    PrivacyState,
    detect_remote_audience,
    filter_l3_facts,
    resolve_privacy_state,
)
from .safety import REFUSAL_TEXT, SafetyPolicy, SecurityViolationError
from .storage import PostgresStore, RedisL1Buffer

__all__ = [
    "ALLOWED_HA_ENTITIES",
    "APARTMENT_ZONES",
    "CallSignals",
    "EgressBlockedError",
    "EgressGuard",
    "EgressRecord",
    "GEMMA_SKILLS",
    "HouseMode",
    "L3Fact",
    "LocalLLMClient",
    "PersonProfile",
    "PersonRegistry",
    "PostgresStore",
    "PresentPerson",
    "PrivacyState",
    "REFUSAL_TEXT",
    "RedisL1Buffer",
    "SafetyPolicy",
    "SecurityViolationError",
    "ZoneConfig",
    "build_default_safety_policy",
    "default_household_registry",
    "detect_remote_audience",
    "filter_l3_facts",
    "resolve_privacy_state",
    "sanitize_untrusted",
    "wrap_untrusted_data",
]
