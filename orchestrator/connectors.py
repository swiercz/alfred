"""Private channel & external schedule connectors: Signal (`signal-cli-rest-api`) and iCal/CalDAV calendar.

Security invariants:
- All incoming external text is sanitized via `sanitize_untrusted` before entering LLM prompts (U20).
- Receipt photos stay strictly local (processed only by local Gemma-4-12B `receipt-reading` skill).
- Dry-run mode when SIGNAL_API_URL / CALENDAR_ICS_URL are not configured.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
import urllib.request
from dataclasses import dataclass
from typing import Any

from .egress import sanitize_untrusted
from .llm_client import LocalLLMClient

log = logging.getLogger("alfred.connectors")


@dataclass
class SignalConnector:
    """REST client for local `signal-cli-rest-api` (private channel for Przemek & Marta)."""

    base_url: str = ""
    sender_number: str = ""
    timeout: int = 15
    dry_run: bool = False

    def __post_init__(self) -> None:
        if not self.base_url:
            self.base_url = os.environ.get("SIGNAL_API_URL", "").rstrip("/")
        if not self.sender_number:
            self.sender_number = os.environ.get("SIGNAL_SENDER_NUMBER", "")
        if not self.base_url or not self.sender_number:
            self.dry_run = True

    def send_message(self, recipient: str, message: str) -> dict[str, Any]:
        payload = {
            "message": message,
            "number": self.sender_number,
            "recipients": [recipient],
        }
        if self.dry_run:
            return {"status": "dry_run", "recipient": recipient, "message": message}
        req = urllib.request.Request(
            f"{self.base_url}/v2/send",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return {"status": "ok", "http": resp.status}

    def receive_messages(self) -> list[dict[str, Any]]:
        """Poll incoming Signal messages and sanitize untrusted text."""
        if self.dry_run:
            return []
        req = urllib.request.Request(
            f"{self.base_url}/v1/receive/{self.sender_number}",
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        out: list[dict[str, Any]] = []
        for item in raw or []:
            env = item.get("envelope") or {}
            dm = env.get("dataMessage") or {}
            text = sanitize_untrusted(str(dm.get("message") or ""))
            attachments = dm.get("attachments") or []
            dm_grp = dm.get("groupInfo") or {}
            if text or attachments:
                out.append(
                    {
                        "source": str(env.get("source") or ""),
                        "timestamp": dm.get("timestamp") or env.get("timestamp"),
                        "text": text,
                        "attachments": attachments,
                        "group_id": str(dm_grp.get("groupId") or ""),
                        "group_name": str(dm_grp.get("name") or ""),
                    }
                )
                continue
            sync_sent = (env.get("syncMessage") or {}).get("sentMessage") or {}
            s_text = sanitize_untrusted(str(sync_sent.get("message") or ""))
            s_att = sync_sent.get("attachments") or []
            s_grp = sync_sent.get("groupInfo") or {}
            if s_text or s_att:
                out.append(
                    {
                        "source": str(env.get("source") or self.sender_number),
                        "destination": str(sync_sent.get("destination") or sync_sent.get("destinationNumber") or ""),
                        "timestamp": sync_sent.get("timestamp") or env.get("timestamp"),
                        "text": s_text,
                        "attachments": s_att,
                        "group_id": str(s_grp.get("groupId") or ""),
                        "group_name": str(s_grp.get("name") or ""),
                    }
                )
        return out

    @staticmethod
    def parse_receipt_locally(local_llm: LocalLLMClient, image_b64: str, *, mime: str = "image/jpeg") -> dict[str, Any]:
        """Process a receipt photo strictly locally via Gemma-4-12B `receipt-reading` skill."""
        return local_llm.run_skill(
            "receipt-reading",
            {},
            image_data_url=f"data:{mime};base64,{image_b64}",
        )


@dataclass(frozen=True)
class CalendarEvent:
    start: dt.datetime
    end: dt.datetime | None
    summary: str
    location: str = ""
    uid: str = ""
    description: str = ""
    owner: str = "household"  # 'household' | 'przemek' | 'marta'
    scope: str = "HOUSEHOLD"  # 'HOUSEHOLD' | 'PRIVATE:przemek' | 'PRIVATE:marta'
    is_work_busy: bool = False


def parse_ics_events(
    ics_text: str,
    *,
    owner: str = "household",
    scope: str = "HOUSEHOLD",
    is_work_busy: bool = False,
) -> list[CalendarEvent]:
    """Zero-dependency iCalendar (.ics) parser supporting VEVENT UID/SUMMARY/DTSTART/DTEND/LOCATION/DESCRIPTION."""
    # Unfold RFC 5545 folded lines
    unfolded = re.sub(r"\r?\n[ \t]", "", ics_text or "")
    events: list[CalendarEvent] = []
    in_event = False
    cur: dict[str, str] = {}

    for raw_line in unfolded.splitlines():
        line = raw_line.strip()
        if line == "BEGIN:VEVENT":
            in_event = True
            cur = {}
            continue
        if line == "END:VEVENT":
            in_event = False
            start = _parse_ics_dt(cur.get("DTSTART", ""))
            raw_summary = sanitize_untrusted(cur.get("SUMMARY", "")).strip()
            summary = "Spotkanie służbowe (zajęty termin)" if is_work_busy else raw_summary
            if start is not None and summary:
                uid = (cur.get("UID") or "").strip() or f"{start.isoformat()}:{summary[:48]}"
                events.append(
                    CalendarEvent(
                        start=start,
                        end=_parse_ics_dt(cur.get("DTEND", "")),
                        summary=summary,
                        location="" if is_work_busy else sanitize_untrusted(cur.get("LOCATION", "")).strip(),
                        uid=uid,
                        description="" if is_work_busy else sanitize_untrusted(cur.get("DESCRIPTION", "")).strip()[:400],
                        owner=owner,
                        scope=scope,
                        is_work_busy=is_work_busy,
                    )
                )
            continue
        if in_event and ":" in line:
            key_part, val = line.split(":", 1)
            key = key_part.split(";", 1)[0].upper()
            cur[key] = val.replace("\\,", ",").replace("\\n", " ")

    events.sort(key=lambda e: e.start)
    return events


def _parse_ics_dt(val: str) -> dt.datetime | None:
    v = (val or "").strip()
    if not v:
        return None
    if v.endswith("Z"):
        try:
            utc_dt = dt.datetime.strptime(v, "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.timezone.utc)
            return utc_dt.astimezone().replace(tzinfo=None)
        except ValueError:
            pass
    for fmt in ("%Y%m%dT%H%M%S", "%Y%m%d"):
        try:
            parsed = dt.datetime.strptime(v, fmt)
            return parsed
        except ValueError:
            continue
    return None


def parse_calendar_feed_spec(raw_spec: str) -> tuple[str, str, str, bool]:
    """Parse an ICS feed spec supporting optional owner prefix:
    - `https://...` -> (url, 'household', 'HOUSEHOLD', False)
    - `przemek:https://...` -> (url, 'przemek', 'PRIVATE:przemek', False)
    - `marta:https://...` -> (url, 'marta', 'PRIVATE:marta', False)
    - `work_busy:https://...` -> (url, 'przemek', 'PRIVATE:przemek', True)
    """
    s = (raw_spec or "").strip()
    low = s.lower()
    for pfx, owner, scope, wb in (
        ("work_busy:", "przemek", "PRIVATE:przemek", True),
        ("przemek_work:", "przemek", "PRIVATE:przemek", True),
        ("przemek:", "przemek", "PRIVATE:przemek", False),
        ("marta:", "marta", "PRIVATE:marta", False),
        ("household:", "household", "HOUSEHOLD", False),
    ):
        if low.startswith(pfx):
            return s[len(pfx) :].strip(), owner, scope, wb
    return s, "household", "HOUSEHOLD", False


@dataclass
class CalendarConnector:
    """Fetches upcoming household & resident events from one or more private iCal/CalDAV URLs."""

    ics_urls: tuple[str, ...] = ()
    timeout: int = 15

    def __post_init__(self) -> None:
        if not self.ics_urls:
            env = os.environ.get("ALFRED_CALENDAR_ICS_URLS", "")
            self.ics_urls = tuple(u.strip() for u in env.split(",") if u.strip())

    def upcoming_events(self, *, days: int = 2, now: dt.datetime | None = None) -> list[CalendarEvent]:
        ref = now or dt.datetime.now()
        if ref.tzinfo is not None:
            ref = ref.astimezone().replace(tzinfo=None)
        end = ref + dt.timedelta(days=days)
        all_events: list[CalendarEvent] = []
        for raw_spec in self.ics_urls:
            url, owner, scope, is_work_busy = parse_calendar_feed_spec(raw_spec)
            if not url:
                continue
            try:
                with urllib.request.urlopen(url, timeout=self.timeout) as resp:
                    text = resp.read().decode("utf-8", errors="replace")
            except Exception as exc:
                log.warning("Failed to fetch iCal feed %s: %s", url, exc)
                continue
            for ev in parse_ics_events(text, owner=owner, scope=scope, is_work_busy=is_work_busy):
                if ref - dt.timedelta(hours=1) <= ev.start <= end:
                    all_events.append(ev)
        all_events.sort(key=lambda e: e.start)
        return all_events
