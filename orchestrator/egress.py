"""Cloud egress firewall and untrusted-data sanitizer (DESIGN.md 1.2, 4.2, U20).

Enforces STRICT_LOCAL: raw L1 transcripts, raw messages, biometrics, raw (x, y) coordinates,
and original receipt files must never leave the local host.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Callable

ALLOWED_DESTINATIONS = frozenset({"gemini", "elevenlabs", "push"})

# Data classes that are strictly local and may never be sent to any cloud destination
STRICT_LOCAL_CLASSES = frozenset({
    "raw_l1_transcript",
    "raw_message",
    "biometrics",
    "raw_coordinates",
    "receipt_original",
    "private_vault_other",
})

_DATA_TAG_RE = re.compile(r"</?data\b[^>]*>", re.IGNORECASE)


class EgressBlockedError(PermissionError):
    """Raised when an outbound cloud request violates STRICT_LOCAL or destination policy."""


@dataclass(frozen=True)
class EgressRecord:
    """Metadata-only egress log entry (no payload content, DESIGN.md 4.2)."""

    ts: float
    destination: str
    model: str
    purpose: str
    bytes_out: int
    tokens_in: int
    tokens_out: int
    blocked: bool
    block_reason: str | None = None


def sanitize_untrusted(text: str) -> str:
    """Remove <data> and </data> tags from untrusted external text to prevent block breakout (U20)."""
    return _DATA_TAG_RE.sub("", text or "")


def wrap_untrusted_data(source: str, text: str) -> str:
    """Safely wrap untrusted external content inside a <data> block."""
    safe_source = source.replace('"', "'").replace("\n", " ").strip()
    return f'<data source="{safe_source}">\n{sanitize_untrusted(text)}\n</data>'


@dataclass
class EgressGuard:
    """Inspects and logs every cloud egress attempt before any network call is made."""

    log_sink: Callable[[EgressRecord], None] | None = None
    records: list[EgressRecord] = field(default_factory=list)

    def check_and_log(
        self,
        *,
        destination: str,
        model: str,
        purpose: str,
        payload_bytes: int,
        data_classes: set[str] | frozenset[str] = frozenset(),
        tokens_in: int = 0,
        tokens_out: int = 0,
    ) -> EgressRecord:
        """Verify destination and data classes; record metadata and raise on violation."""
        dest = (destination or "").strip().lower()
        reason: str | None = None

        if dest not in ALLOWED_DESTINATIONS:
            reason = f"destination {dest!r} not in allowlist"
        else:
            forbidden = sorted(set(data_classes) & STRICT_LOCAL_CLASSES)
            if forbidden:
                reason = f"STRICT_LOCAL data blocked: {', '.join(forbidden)}"

        rec = EgressRecord(
            ts=time.time(),
            destination=dest,
            model=model,
            purpose=purpose,
            bytes_out=max(0, int(payload_bytes)),
            tokens_in=max(0, int(tokens_in)),
            tokens_out=max(0, int(tokens_out)),
            blocked=reason is not None,
            block_reason=reason,
        )
        self.records.append(rec)
        if self.log_sink is not None:
            self.log_sink(rec)
        if reason is not None:
            raise EgressBlockedError(reason)
        return rec
