"""End-to-end voice/text turn handler (DESIGN.md 1.2, 1.4, 1.7, 3.2, 4.3).

Combines:
1. Fast sub-ms query routing (`classify_query`)
2. Context filtering (`filter_l3_facts`) + context-sensitivity downgrade (Fail-Safe Local:
   any matched health/finance/PRIVATE fact forces local Bocian, never Gemini!)
3. Streaming sentence-by-sentence output (`SentenceChunker`) to TTS callback
4. Hardcoded `SafetyPolicy` enforcement on every HA / house-mode tool call
5. Automatic local Bocian fallback when Gemini is unavailable
"""

from __future__ import annotations

import concurrent.futures
import datetime as dt
import json
import logging
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

log = logging.getLogger("alfred.turn_handler")

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "prompts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "prompts"))

import loader as prompt_loader  # noqa: E402

from .egress import sanitize_untrusted
from .household_ledger import ExpenseManager, ShoppingListManager, format_pln
from .llm_client import LocalLLMClient
from .privacy import L3Fact, PrivacyState, allowed_scopes_for_turn, filter_l3_facts
from .priority_guard import get_priority_guard
from .router import RouteDecision, RouteTarget, classify_query
from .safety import REFUSAL_TEXT, DeviceState, SafetyPolicy, SecurityViolationError
from .storage import PostgresStore
from .streaming import GeminiClient, SentenceChunker, stream_openai_sse

_AUDIT_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="alfred-audit")

SENSITIVE_FACT_CATEGORIES = frozenset({"health", "finance"})

_FORGET_CMD_RE = re.compile(
    r"^\s*(?:alfred(?:zie)?[\s,]*)?(?:zapomnij(?:\s+to|\s+ostatni[ąae]\s+(?:minut[ęe]|chwil[ęe]|zdanie|rozmow[ęe]))?|skasuj\s+ostatni[ąae]\s+(?:minut[ęe]|zdanie))\s*[\.!\?]*$",
    re.IGNORECASE,
)
_PRIVATE_ON_RE = re.compile(
    r"^\s*(?:alfred(?:zie)?[\s,]*)?(?:włącz\s+)?tryb\s+prywatny\s*[\.!\?]*$",
    re.IGNORECASE,
)
_PRIVATE_OFF_RE = re.compile(
    r"^\s*(?:alfred(?:zie)?[\s,]*)?(?:wyłącz\s+tryb\s+prywatny|koniec\s+trybu\s+prywatnego)\s*[\.!\?]*$",
    re.IGNORECASE,
)


def has_sensitive_context(facts: Iterable[L3Fact]) -> bool:
    """True if any retrieved fact belongs to a private vault, SECRET flag, or sensitive category (Fail-Safe Local)."""
    for f in facts:
        if f.scope.startswith("PRIVATE:") or "SECRET" in f.flags or f.category in SENSITIVE_FACT_CATEGORIES:
            return True
    return False


def has_sensitive_items(items: Iterable[Mapping[str, Any]]) -> bool:
    """True if any structured item (digest, reminder, calendar event) carries PRIVATE:* scope or SECRET flag."""
    for item in items:
        scope = str(item.get("scope") or "HOUSEHOLD")
        flags = item.get("flags") or ()
        if scope.startswith("PRIVATE:") or "SECRET" in flags:
            return True
    return False


def _clip_text(text: str, max_chars: int) -> str:
    """Collapse excessive whitespace and truncate safely so Bocian prefill TTFT stays sub-2s."""
    s = re.sub(r"\s+", " ", (text or "").strip())
    if len(s) <= max_chars:
        return s
    return s[: max(1, max_chars - 1)].rstrip() + "…"


_PL_MONTHS_GEN = (
    "",
    "stycznia",
    "lutego",
    "marca",
    "kwietnia",
    "maja",
    "czerwca",
    "lipca",
    "sierpnia",
    "września",
    "października",
    "listopada",
    "grudnia",
)
_PL_WEEKDAY_STEMS = ("poniedział", "wtork", "środ", "czwart", "piąt", "sobot", "niedziel")


def collect_agenda_items(
    *,
    pg: Any = None,
    calendar: Any = None,
    allowed_scopes: Sequence[str] = ("HOUSEHOLD",),
    horizon_days: int = 2,
    now: dt.datetime | None = None,
) -> list[dict[str, Any]]:
    """Collect upcoming calendar events + active proactive reminders restricted to `allowed_scopes`."""
    scopes = set(str(s) for s in (allowed_scopes or ()) if s)
    if not scopes:
        return []
    items: list[dict[str, Any]] = []
    has_cal = False
    if calendar is not None:
        if hasattr(calendar, "has_sources"):
            has_cal = bool(calendar.has_sources())
        else:
            has_cal = bool(getattr(calendar, "ics_urls", None))
    if has_cal:
        from .connectors import describe_event_timing  # noqa: PLC0415

        try:
            for ev in calendar.upcoming_events(days=max(1, int(horizon_days)), now=now):
                if str(getattr(ev, "scope", "HOUSEHOLD") or "HOUSEHOLD") not in scopes:
                    continue
                is_ad = bool(getattr(ev, "all_day", False))
                timing = (
                    describe_event_timing(ev.start, getattr(ev, "end", None), all_day=is_ad, now=now)
                    if getattr(ev, "start", None)
                    else {}
                )
                items.append(
                    {
                        "kind": "calendar",
                        "title": str(ev.summary or ""),
                        "details": str(ev.description or ""),
                        "when": ev.start.strftime("%Y-%m-%d %H:%M") if getattr(ev, "start", None) else "",
                        "when_human": timing.get("when_human") or "",
                        "relative_label": timing.get("relative_label") or "",
                        "day_bucket": timing.get("day_bucket") or "",
                        "all_day": is_ad,
                        "location": str(ev.location or ""),
                        "scope": str(ev.scope or "HOUSEHOLD"),
                        "calendar_name": str(getattr(ev, "calendar_name", "") or ""),
                        "category": str(getattr(ev, "category", "shared") or "shared"),
                        "concerns": list(getattr(ev, "concerns", ()) or ()),
                        "concerns_label": str(getattr(ev, "concerns_label", "") or ""),
                        "concerns_method": str(getattr(ev, "concerns_method", "") or ""),
                        "flags": [],
                    }
                )
        except Exception as exc:
            log.debug("collect_agenda_items: calendar fetch skipped: %s", exc)
    if pg is not None and hasattr(pg, "fetch_upcoming_reminders"):
        try:
            rems = pg.fetch_upcoming_reminders(
                horizon_hours=max(24, int(horizon_days) * 24),
                allowed_scopes=list(scopes),
                limit=10,
            )
            items.extend(rems)
        except Exception as exc:
            log.debug("collect_agenda_items: reminders fetch skipped: %s", exc)
    items.sort(key=lambda it: str(it.get("when") or "9999"))
    cap = 15 if int(horizon_days or 2) >= 7 else 10
    return items[:cap]


def filter_l3_for_daily_agenda(
    facts: Sequence[L3Fact],
    *,
    now: dt.datetime | None = None,
    max_age_days: int = 14,
) -> list[L3Fact]:
    """Keep only timely/event L3 facts for daily agenda queries so months-old notes never flood 'Co na dzisiaj?'."""
    ref = (now or dt.datetime.now()).date()
    tomorrow = ref + dt.timedelta(days=1)
    date_markers = (
        ref.strftime("%Y-%m-%d"),
        ref.strftime("%d.%m"),
        f"{ref.day} {_PL_MONTHS_GEN[ref.month]}",
        tomorrow.strftime("%Y-%m-%d"),
        tomorrow.strftime("%d.%m"),
        f"{tomorrow.day} {_PL_MONTHS_GEN[tomorrow.month]}",
    )
    today_wd = _PL_WEEKDAY_STEMS[ref.weekday()]
    tomorrow_wd = _PL_WEEKDAY_STEMS[tomorrow.weekday()]

    kept: list[L3Fact] = []
    for f in facts:
        low = (f.content or "").lower()
        has_explicit_date = any(m in low for m in date_markers)
        if has_explicit_date:
            kept.append(f)
            continue
        src = getattr(f, "source_date", None)
        if not src:
            # Synthetic facts without source_date (e.g. unit tests): keep events only
            if f.category == "events":
                kept.append(f)
            continue
        try:
            src_date = dt.date.fromisoformat(str(src)[:10])
        except ValueError:
            continue
        age_days = (ref - src_date).days
        if age_days <= max_age_days and (
            f.category == "events"
            or today_wd in low
            or tomorrow_wd in low
            or "dzisiaj" in low
            or "dziś" in low
            or "jutro" in low
        ):
            kept.append(f)
    return kept


@dataclass
class TurnResult:
    route: RouteTarget
    backend: str  # 'bocian' | 'gemini' | 'policy_block' | 'system_command'
    sentences: list[str] = field(default_factory=list)
    has_more: bool = False
    tool_results: list[dict[str, Any]] = field(default_factory=list)
    blocked_tools: list[str] = field(default_factory=list)
    private_channel_note: str | None = None
    signal_details: str | None = None
    chime_confirm: bool = False

    @property
    def text(self) -> str:
        return " ".join(self.sentences)


class TurnHandler:
    """Executes one user turn end-to-end with zero-leak cloud gating and incremental TTS streaming."""

    def __init__(
        self,
        *,
        local_llm: LocalLLMClient,
        safety: SafetyPolicy,
        gemini: GeminiClient | None = None,
        pg: PostgresStore | None = None,
        calendar: Any = None,
        ha_tools_schema: list[dict[str, Any]] | None = None,
        tool_executor: Callable[[str, dict[str, Any]], Any] | None = None,
        on_forget: Callable[[str, int], None] | None = None,
        on_private_mode: Callable[[str, bool], None] | None = None,
        on_calendar_changed: Callable[[], None] | None = None,
        on_shopping_changed: Callable[[], None] | None = None,
        on_expense_changed: Callable[[], None] | None = None,
    ) -> None:
        self.local_llm = local_llm
        self.safety = safety
        self.gemini = gemini
        self.pg = pg
        self.calendar = calendar
        self.ha_tools_schema = ha_tools_schema or []
        self.tool_executor = tool_executor
        self.on_forget = on_forget
        self.on_private_mode = on_private_mode
        self.on_calendar_changed = on_calendar_changed
        self.on_shopping_changed = on_shopping_changed
        self.on_expense_changed = on_expense_changed

    def handle_turn(
        self,
        *,
        question: str,
        requester_id: str,
        speaker_name: str,
        zone: str,
        channel: str,  # 'public' | 'private'
        privacy: PrivacyState,
        voice_access: str = "full",
        now_label: str = "",
        presence_label: str = "",
        l3_candidates: Iterable[L3Fact] = (),
        l2_summary: str = "",
        historical_l2: Sequence[Mapping[str, Any]] = (),
        chat_messages: Sequence[Mapping[str, Any]] = (),
        message_digests: Sequence[Mapping[str, Any]] = (),
        agenda_items: Sequence[Mapping[str, Any]] = (),
        kg_relations: Sequence[Mapping[str, Any]] = (),
        daily_agenda_query: bool = False,
        household_roster: str = "",
        domain_context: Sequence[Mapping[str, Any]] = (),
        recent_l1: Sequence[Mapping[str, Any]] = (),
        pre_decision: RouteDecision | None = None,
        device_state: DeviceState | None = None,
        query_embedding: Sequence[float] | None = None,
        on_sentence: Callable[[str], None] | None = None,
    ) -> TurnResult:
        """Route, filter context, execute tools or stream sentences to `on_sentence` (TTS)."""
        # Hardcoded deterministic privacy commands BEFORE any LLM or cloud router (DESIGN.md 1.2, F16)
        if _FORGET_CMD_RE.match(question or ""):
            if self.on_forget is not None:
                self.on_forget(zone, 60)
            if self.pg is not None:
                self.pg.delete_recent_l1(zone=zone, seconds=60)
            sents, has_more = self._emit_text("Zapomniałem ostatnią minutę.", on_sentence)
            return TurnResult(route=RouteTarget.LOCAL_PRIVATE, backend="system_command", sentences=sents, has_more=has_more)

        if _PRIVATE_ON_RE.match(question or ""):
            if self.on_private_mode is not None:
                self.on_private_mode(zone, True)
            sents, has_more = self._emit_text("Tryb prywatny włączony.", on_sentence)
            return TurnResult(route=RouteTarget.LOCAL_PRIVATE, backend="system_command", sentences=sents, has_more=has_more)

        if _PRIVATE_OFF_RE.match(question or ""):
            if self.on_private_mode is not None:
                self.on_private_mode(zone, False)
            sents, has_more = self._emit_text("Tryb prywatny wyłączony.", on_sentence)
            return TurnResult(route=RouteTarget.LOCAL_PRIVATE, backend="system_command", sentences=sents, has_more=has_more)

        # Acquire critical-path priority lease so any low-priority sentiment job yields immediately
        with get_priority_guard().critical_lease(f"{channel}:{zone}"):
            return self._handle_turn_body(
                question=question,
                requester_id=requester_id,
                speaker_name=speaker_name,
                zone=zone,
                channel=channel,
                privacy=privacy,
                voice_access=voice_access,
                now_label=now_label,
                presence_label=presence_label,
                l3_candidates=l3_candidates,
                l2_summary=l2_summary,
                historical_l2=historical_l2,
                chat_messages=chat_messages,
                message_digests=message_digests,
                agenda_items=agenda_items,
                kg_relations=kg_relations,
                daily_agenda_query=daily_agenda_query,
                household_roster=household_roster,
                domain_context=domain_context,
                recent_l1=recent_l1,
                pre_decision=pre_decision,
                device_state=device_state,
                query_embedding=query_embedding,
                on_sentence=on_sentence,
            )

    def _handle_turn_body(
        self,
        *,
        question: str,
        requester_id: str,
        speaker_name: str,
        zone: str,
        channel: str,
        privacy: PrivacyState,
        voice_access: str = "full",
        now_label: str = "",
        presence_label: str = "",
        l3_candidates: Iterable[L3Fact] = (),
        l2_summary: str = "",
        historical_l2: Sequence[Mapping[str, Any]] = (),
        chat_messages: Sequence[Mapping[str, Any]] = (),
        message_digests: Sequence[Mapping[str, Any]] = (),
        agenda_items: Sequence[Mapping[str, Any]] = (),
        kg_relations: Sequence[Mapping[str, Any]] = (),
        daily_agenda_query: bool = False,
        household_roster: str = "",
        domain_context: Sequence[Mapping[str, Any]] = (),
        recent_l1: Sequence[Mapping[str, Any]] = (),
        pre_decision: RouteDecision | None = None,
        device_state: DeviceState | None = None,
        query_embedding: Sequence[float] | None = None,
        on_sentence: Callable[[str], None] | None = None,
    ) -> TurnResult:

        cloud_ok = self.gemini is not None and bool(self.gemini.api_key)
        decision = (
            pre_decision
            if pre_decision is not None
            else classify_query(
                question,
                private_mode=privacy.private_mode,
                cloud_available=cloud_ok,
                query_embedding=query_embedding,
            )
        )
        # Collect audit/training DB writes and execute them concurrently WITH LLM streaming
        # (0 ms added to TTFT, 100% flushed before handle_turn returns!).
        deferred_writes: list[Callable[[], None]] = []
        if decision.needs_background_label and self.pg is not None:
            pg_ref = self.pg
            deferred_writes.append(
                lambda: pg_ref.enqueue_router_sample(question, decision.target.value, decision.confidence)
            )

        # Filter L3 facts according to channel & HouseMode (and audit vault reads)
        def _audit_vault(fact: L3Fact) -> None:
            if self.pg is not None:
                pg_ref = self.pg
                deferred_writes.append(
                    lambda f=fact: pg_ref.log_vault_access(
                        owner_id=f.owner_id,
                        record_type="fact",
                        record_id=f.fact_id,
                        accessor=requester_id,
                        purpose="turn_context",
                        channel=channel,
                    )
                )

        allowed_facts, private_note = filter_l3_facts(
            l3_candidates,
            privacy,
            channel=channel,
            requester_id=requester_id,
            on_vault_read=_audit_vault,
        )

        raw_chat_msgs = list(chat_messages or ())
        hist_l2_list = list(historical_l2 or ())
        digests_list = list(message_digests or ())
        agenda_list = list(agenda_items or ())
        kg_rels_list = list(kg_relations or ())
        domain_ctx_list = list(domain_context or ())
        recent_l1_list = list(recent_l1 or ())
        roster_line = (household_roster or "").strip()

        has_sensitive_domain = any(
            bool(d.get("strict_local"))
            or str(d.get("scope") or "").startswith("PRIVATE:")
            or str(d.get("category") or "").lower() in ("finance", "health", "contacts", "sentiment")
            for d in domain_ctx_list
            if isinstance(d, Mapping)
        )

        route = decision.target
        # Layer 0 Context Sensitivity Gate: if retrieved context has PRIVATE:*, SECRET, health/finance/contacts/sentiment,
        # PRIVATE:* KG relations/agenda/digests, OR STRICT_LOCAL raw chat messages / historical L2 / raw L1 transcripts,
        # force LOCAL_PRIVATE (Bocian) with ZERO cloud egress!
        if route in (RouteTarget.GEMINI_GENERAL, RouteTarget.GEMINI_WITH_CONTEXT):
            if (
                has_sensitive_context(allowed_facts)
                or has_sensitive_items(kg_rels_list)
                or has_sensitive_items(agenda_list)
                or has_sensitive_items(digests_list)
                or has_sensitive_domain
                or raw_chat_msgs
                or hist_l2_list
                or recent_l1_list
            ):
                route = RouteTarget.LOCAL_PRIVATE
            elif (
                allowed_facts
                or kg_rels_list
                or l2_summary
                or digests_list
                or agenda_list
                or domain_ctx_list
                or daily_agenda_query
                or roster_line
            ):
                route = RouteTarget.GEMINI_WITH_CONTEXT

        # Include public household roster whenever provided (callers omit it for pure GEMINI_GENERAL
        # encyclopedic queries with no known-person mention, keeping them lightweight with data_classes=set()).
        eff_roster = roster_line if (roster_line and route != RouteTarget.LOCAL_HA) else ""

        cloud_safe_domain = [
            d for d in domain_ctx_list
            if isinstance(d, Mapping)
            and not d.get("strict_local")
            and not str(d.get("scope") or "").startswith("PRIVATE:")
            and str(d.get("category") or "").lower() not in ("finance", "health", "contacts", "sentiment")
        ]

        facts_text_local = self._format_facts(
            allowed_facts,
            l2_summary,
            private_note,
            historical_l2=hist_l2_list,
            chat_messages=raw_chat_msgs,
            message_digests=digests_list,
            agenda_items=agenda_list,
            kg_relations=kg_rels_list,
            domain_context=domain_ctx_list,
            recent_l1=recent_l1_list,
            daily_agenda_query=daily_agenda_query,
            household_roster=eff_roster,
        )
        facts_text_cloud = self._format_facts(
            allowed_facts,
            l2_summary,
            private_note,
            historical_l2=(),
            chat_messages=(),
            message_digests=digests_list,
            agenda_items=agenda_list,
            kg_relations=kg_rels_list,
            domain_context=cloud_safe_domain,
            recent_l1=(),
            daily_agenda_query=daily_agenda_query,
            household_roster=eff_roster,
        )

        # Kick off deferred vault/router audit writes asynchronously right before LLM call
        audit_future: concurrent.futures.Future | None = None
        if deferred_writes:
            def _run_audits() -> None:
                for fn in deferred_writes:
                    try:
                        fn()
                    except Exception as exc:
                        log.debug("Deferred turn audit write failed: %s", exc)

            audit_future = _AUDIT_POOL.submit(_run_audits)

        try:
            # Ultra-fast deterministic direct-answer path for clean factual purchase/receipt/category lookups (<150ms!)
            direct_ledger_ans = ""
            if (
                route != RouteTarget.LOCAL_HA
                and domain_ctx_list
                and not agenda_list
                and not raw_chat_msgs
                and not digests_list
                and not hist_l2_list
                and not recent_l1_list
            ):
                for _dc in domain_ctx_list:
                    if isinstance(_dc, Mapping) and _dc.get("kind") == "expenses_ledger" and _dc.get("direct_answer"):
                        direct_ledger_ans = str(_dc.get("direct_answer") or "").strip()
                        break
            if direct_ledger_ans:
                sents, has_more = self._emit_text(direct_ledger_ans, on_sentence)
                return TurnResult(
                    route=RouteTarget.LOCAL_PRIVATE,
                    backend="ledger_direct",
                    sentences=sents,
                    has_more=has_more,
                    private_channel_note=private_note,
                )

            if route == RouteTarget.LOCAL_HA:
                return self._handle_ha_turn(
                    question=question,
                    requester_id=requester_id,
                    speaker_name=speaker_name,
                    channel=channel,
                    privacy=privacy,
                    voice_access=voice_access,
                    now_label=now_label,
                    presence_label=presence_label,
                    facts_text=facts_text_local,
                    device_state=device_state,
                    on_sentence=on_sentence,
                    private_note=private_note,
                )

            if route in (RouteTarget.GEMINI_GENERAL, RouteTarget.GEMINI_WITH_CONTEXT) and self.gemini is not None:
                has_ctx = bool(
                    allowed_facts
                    or kg_rels_list
                    or l2_summary
                    or digests_list
                    or agenda_list
                    or daily_agenda_query
                    or eff_roster
                )
                try:
                    return self._handle_gemini_stream(
                        route=route,
                        question=question,
                        speaker_name=speaker_name,
                        now_label=now_label,
                        facts_text=facts_text_cloud,
                        has_context=has_ctx,
                        on_sentence=on_sentence,
                        private_note=private_note,
                    )
                except Exception as exc:
                    # Seamless offline/API fallback to local Bocian
                    log.warning("Gemini request failed (%s), falling back to local Bocian", exc)
                    route = RouteTarget.LOCAL_PRIVATE

            return self._handle_local_voice_stream(
                route=route,
                question=question,
                speaker_name=speaker_name,
                privacy=privacy,
                now_label=now_label,
                presence_label=presence_label,
                facts_text=facts_text_local,
                on_sentence=on_sentence,
                private_note=private_note,
            )
        finally:
            if audit_future is not None:
                try:
                    audit_future.result(timeout=3.0)
                except Exception:
                    pass

    def _handle_ha_turn(
        self,
        *,
        question: str,
        requester_id: str,
        speaker_name: str,
        channel: str,
        privacy: PrivacyState,
        voice_access: str,
        now_label: str,
        presence_label: str,
        facts_text: str,
        device_state: DeviceState | None,
        on_sentence: Callable[[str], None] | None,
        private_note: str | None,
    ) -> TurnResult:
        inputs = {
            "facts": facts_text or "brak",
            "speaker": speaker_name,
            "now": now_label,
            "presence": presence_label,
            "house_mode": privacy.mode.value,
            "mode_rules": private_note or "",
            "question": question,
        }
        resp = self.local_llm.run_skill(
            "house-control",
            inputs,
            tools=self.ha_tools_schema,
            extra_body={"cache_prompt": True, "id_slot": 1},
        )
        msg = (resp.get("choices") or [{}])[0].get("message") or {}
        tool_calls = msg.get("tool_calls") or []

        if not tool_calls:
            text = (msg.get("content") or "").strip()
            sents, has_more = self._emit_text(text, on_sentence)
            return TurnResult(
                route=RouteTarget.LOCAL_HA,
                backend="bocian",
                sentences=sents,
                has_more=has_more,
                private_channel_note=private_note,
            )

        executed: list[dict[str, Any]] = []
        blocked: list[str] = []
        cal_confirmations: list[str] = []
        cal_errors: list[str] = []
        for tc in tool_calls:
            fn = tc.get("function") or {}
            name = str(fn.get("name") or "")
            raw_args = fn.get("arguments") or "{}"
            args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            try:
                if name == "ha_mcp_call":
                    self.safety.check_ha_call(
                        args.get("domain", ""),
                        args.get("service", ""),
                        args.get("entity_id", ""),
                        args.get("data"),
                        voice_access=voice_access,
                        device_state=device_state,
                    )
                elif name == "set_house_mode":
                    self.safety.check_house_mode(args.get("mode", ""), voice_access=voice_access)
                elif name == "update_shopping_list":
                    if voice_access == "none":
                        raise SecurityViolationError("voice_access='none' cannot update shopping list")
                elif name == "log_expense":
                    if voice_access != "full":
                        raise SecurityViolationError("Tylko domownicy mogą zapisywać wydatki")
                elif name == "create_calendar_event":
                    if voice_access != "full":
                        raise SecurityViolationError("Tylko domownicy mogą dodawać wydarzenia do kalendarza")
                elif name == "ha_get_state":
                    if voice_access == "none":
                        raise SecurityViolationError("voice_access='none' cannot read sensor states")
                elif name == "create_reminder":
                    if voice_access != "full":
                        raise SecurityViolationError("Tylko domownicy mogą ustawiać przypomnienia")
                else:
                    raise SecurityViolationError(f"unknown tool {name!r}")
            except SecurityViolationError as exc:
                blocked.append(f"{name}: {exc}")
                self._log_action(requester_id, channel, name, args, str(exc), blocked=True)
                continue

            if name == "ha_get_state":
                ent_id = str(args.get("entity_id") or "").strip()
                try:
                    res = self.tool_executor(name, args) if self.tool_executor else {"entity_id": ent_id, "state": "unavailable"}
                    executed.append({"tool": name, "args": args, "result": res})
                    self._log_action(requester_id, channel, name, args, "ok", blocked=False)
                    if isinstance(res, dict):
                        st_val = res.get("state")
                        attrs = res.get("attributes") or {}
                        fname = attrs.get("friendly_name") or ent_id
                        unit = attrs.get("unit_of_measurement") or ""
                        cur_temp = attrs.get("current_temperature")
                        if cur_temp is not None:
                            cal_confirmations.append(f"{fname}: aktualnie {cur_temp} °C (tryb: {st_val}).")
                        elif st_val in ("on", "open"):
                            cal_confirmations.append(f"{fname} jest otwarte / włączone.")
                        elif st_val in ("off", "closed"):
                            cal_confirmations.append(f"{fname} jest zamknięte / wyłączone.")
                        elif st_val not in (None, "", "unavailable", "unknown"):
                            cal_confirmations.append(f"{fname}: {st_val}{(' ' + str(unit)) if unit else ''}.")
                        else:
                            cal_errors.append(f"Nie udało się odczytać stanu {fname} z Home Assistant.")
                except Exception as exc:
                    cal_errors.append(f"Błąd odczytu stanu HA: {exc}")
                    self._log_action(requester_id, channel, name, args, f"error: {exc}", blocked=False)
                continue

            if name == "create_reminder" and self.pg is not None and hasattr(self.pg, "create_proactive_reminder"):
                try:
                    allowed_sc = list(allowed_scopes_for_turn(privacy, channel=channel, requester_id=requester_id)) or ["HOUSEHOLD"]
                    req_priv = bool(args.get("private", False))
                    priv_scope = f"PRIVATE:{requester_id}"
                    if req_priv and priv_scope not in allowed_sc:
                        raise PermissionError("Nie mogę zapisać prywatnego przypomnienia w trybie publicznym — wyślij przez Signal 1:1.")
                    eff_sc = priv_scope if req_priv else "HOUSEHOLD"
                    rem_title = str(args.get("title") or "").strip()
                    due_raw = str(args.get("due_at") or "").strip()
                    due_dt = dt.datetime.fromisoformat(due_raw.replace("Z", "+00:00"))
                    if due_dt.tzinfo is None:
                        due_dt = due_dt.replace(tzinfo=dt.datetime.now().astimezone().tzinfo)
                    rem_id = self.pg.create_proactive_reminder(
                        title=rem_title,
                        due_at=due_dt,
                        scope=eff_sc,
                        owner_id=requester_id,
                        location=str(args.get("location") or "").strip() or None,
                        details=str(args.get("details") or "").strip() or None,
                        source="voice" if channel != "private" else "signal",
                    )
                    executed.append({"tool": name, "args": args, "result": {"reminder_id": rem_id, "scope": eff_sc}})
                    self._log_action(requester_id, channel, name, args, "ok", blocked=False)
                    cal_confirmations.append(
                        f"Zapisałem przypomnienie „{rem_title}” na {due_dt.strftime('%d.%m.%Y o %H:%M')}."
                    )
                except Exception as exc:
                    cal_errors.append(f"Błąd zapisu przypomnienia: {exc}")
                    self._log_action(requester_id, channel, name, args, f"error: {exc}", blocked=False)
                continue

            if name == "update_shopping_list" and self.pg is not None and hasattr(self.pg, "_tx"):
                try:
                    smgr = ShoppingListManager(self.pg, on_changed=self.on_shopping_changed)
                    act = str(args.get("action") or "add").strip().lower()
                    item_txt = str(args.get("item") or "").strip()
                    allowed_sc = list(allowed_scopes_for_turn(privacy, channel=channel, requester_id=requester_id)) or ["HOUSEHOLD"]
                    req_priv = bool(args.get("private", False))
                    can_priv = f"PRIVATE:{requester_id}" in allowed_sc
                    if req_priv and not can_priv:
                        raise PermissionError("Nie mogę zapisać prywatnej pozycji zakupów w trybie publicznym — wyślij przez Signal 1:1.")
                    is_priv = req_priv and can_priv
                    if act == "add":
                        sres = smgr.add_item(
                            item_txt,
                            quantity=str(args.get("quantity") or ""),
                            store=str(args.get("store") or ""),
                            category=str(args.get("category") or ""),
                            priority=str(args.get("priority") or "normal"),
                            private=is_priv,
                            added_by=requester_id,
                            source="signal" if channel == "private" else "voice",
                        )
                        qty_s = f" ({sres['quantity']})" if sres.get("quantity") else ""
                        st_s = f" [{sres['store']}]" if sres.get("store") else ""
                        cal_confirmations.append(f"Dodałem „{sres['name']}{qty_s}{st_s}” do listy zakupów.")
                    else:
                        sres = smgr.mark_by_name(item_txt, action=act, allowed_scopes=allowed_sc)
                        if sres.get("matched"):
                            verb = "Odhaczyłem" if act == "done" else "Usunąłem"
                            cal_confirmations.append(f"{verb} „{item_txt}” z listy zakupów.")
                        else:
                            cal_confirmations.append(f"Nie znalazłem „{item_txt}” na liście zakupów.")
                    if self.tool_executor is not None:
                        try:
                            self.tool_executor(name, args)
                        except Exception:
                            pass
                    executed.append({"tool": name, "args": args, "result": sres})
                    self._log_action(requester_id, channel, name, args, "ok", blocked=False)
                except Exception as exc:
                    cal_errors.append(f"Błąd listy zakupów: {exc}")
                    self._log_action(requester_id, channel, name, args, f"error: {exc}", blocked=False)
                continue

            if name == "log_expense" and self.pg is not None and hasattr(self.pg, "_tx"):
                try:
                    emgr = ExpenseManager(self.pg, on_changed=self.on_expense_changed)
                    allowed_sc = list(allowed_scopes_for_turn(privacy, channel=channel, requester_id=requester_id)) or ["HOUSEHOLD"]
                    req_priv = bool(args.get("private", False))
                    can_priv = f"PRIVATE:{requester_id}" in allowed_sc
                    if req_priv and not can_priv:
                        raise PermissionError("Nie mogę zapisać prywatnego wydatku w trybie publicznym — wyślij przez Signal 1:1.")
                    is_priv = req_priv and can_priv
                    eff_payer = str(args.get("paid_by") or requester_id or "przemek")
                    eff_ben = str(args.get("beneficiary") or args.get("for_who") or "")
                    if bool(args.get("recurring", False)):
                        eres = emgr.add_recurring(
                            title=str(args.get("title") or "Stały wydatek"),
                            amount=args.get("amount"),
                            currency=str(args.get("currency") or "PLN"),
                            category=str(args.get("category") or ""),
                            merchant=str(args.get("merchant") or ""),
                            private=is_priv,
                            paid_by=eff_payer,
                            beneficiary=eff_ben,
                            cadence=str(args.get("cadence") or "monthly"),
                            day_of_month=args.get("day_of_month"),
                        )
                        amt_lbl = format_pln(eres["amount"], eres["currency"]) if eres.get("amount") is not None else "kwota zmienna"
                        cal_confirmations.append(
                            f"Dodałem wydatek powtarzalny „{eres['title']}” — {amt_lbl} ({eres['cadence']})."
                        )
                    else:
                        eres = emgr.add_expense(
                            title=str(args.get("title") or "Wydatek"),
                            amount=args.get("amount"),
                            currency=str(args.get("currency") or "PLN"),
                            category=str(args.get("category") or ""),
                            merchant=str(args.get("merchant") or ""),
                            private=is_priv,
                            paid_by=eff_payer,
                            beneficiary=eff_ben,
                            expense_date=args.get("expense_date") or None,
                            source="signal" if channel == "private" else "voice",
                        )
                        cal_confirmations.append(
                            f"Zapisałem wydatek „{eres['title']}” — {format_pln(eres['amount'], eres['currency'])} ({eres['category']})."
                        )
                    executed.append({"tool": name, "args": args, "result": eres})
                    self._log_action(requester_id, channel, name, args, "ok", blocked=False)
                except Exception as exc:
                    cal_errors.append(f"Błąd zapisu wydatku: {exc}")
                    self._log_action(requester_id, channel, name, args, f"error: {exc}", blocked=False)
                continue

            if name == "create_calendar_event":
                if self.calendar is None or not hasattr(self.calendar, "create_event"):
                    err_msg = "Integracja zapisu do kalendarza Google nie jest jeszcze skonfigurowana."
                    cal_errors.append(err_msg)
                    self._log_action(requester_id, channel, name, args, err_msg, blocked=False)
                    continue
                allowed_cal_scopes = list(allowed_scopes_for_turn(privacy, channel=channel, requester_id=requester_id))
                if not allowed_cal_scopes and voice_access == "full":
                    allowed_cal_scopes = ["HOUSEHOLD"]
                try:
                    res = self.calendar.create_event(
                        title=str(args.get("title") or "").strip(),
                        start=str(args.get("start") or "").strip(),
                        end=str(args.get("end") or "").strip() or None,
                        duration_minutes=int(args.get("duration_minutes") or 60),
                        location=str(args.get("location") or "").strip(),
                        description=str(args.get("description") or "").strip(),
                        all_day=bool(args.get("all_day", False)),
                        target_calendar=str(args.get("calendar") or "").strip(),
                        requester_id=requester_id,
                        allowed_scopes=allowed_cal_scopes,
                    )
                    if self.on_calendar_changed is not None:
                        try:
                            self.on_calendar_changed()
                        except Exception:
                            pass
                    executed.append({"tool": name, "args": args, "result": res})
                    self._log_action(requester_id, channel, name, args, "ok", blocked=False)
                    ev_title = str(res.get("title") or args.get("title") or "wydarzenie")
                    cal_nm = str(res.get("calendar_name") or "kalendarza")
                    st_raw = str(res.get("start") or args.get("start") or "")
                    when_lbl = st_raw[:16].replace("T", " o ") if "T" in st_raw else st_raw
                    cal_confirmations.append(f"Dodałem „{ev_title}” do kalendarza {cal_nm} ({when_lbl}).")
                except (ValueError, PermissionError, RuntimeError) as exc:
                    err_txt = str(exc)
                    cal_errors.append(err_txt)
                    self._log_action(requester_id, channel, name, args, f"error: {err_txt}", blocked=False)
                continue

            if name == "create_reminder":
                if self.pg is None or not hasattr(self.pg, "create_reminder"):
                    err_msg = "Magazyn przypomnień jest niedostępny."
                    cal_errors.append(err_msg)
                    self._log_action(requester_id, channel, name, args, err_msg, blocked=False)
                    continue
                is_priv = bool(args.get("private", False))
                allowed_rem_scopes = list(allowed_scopes_for_turn(privacy, channel=channel, requester_id=requester_id))
                if is_priv and f"PRIVATE:{requester_id}" not in allowed_rem_scopes:
                    err_msg = "Nie mogę zapisać prywatnego przypomnienia w trybie wspólnym — napisz na Signal 1:1 lub gdy jesteś sam."
                    cal_errors.append(err_msg)
                    executed.append({"tool": name, "args": args, "result": {"error": err_msg}})
                    self._log_action(requester_id, channel, name, args, f"blocked: {err_msg}", blocked=True)
                    continue
                rem_scope = f"PRIVATE:{requester_id}" if is_priv else "HOUSEHOLD"
                rem_title = str(args.get("title") or "").strip()
                rem_due_raw = str(args.get("due_at") or "").strip()
                if not rem_title or not rem_due_raw:
                    err_msg = "Podaj tytuł oraz datę i godzinę przypomnienia."
                    cal_errors.append(err_msg)
                    self._log_action(requester_id, channel, name, args, err_msg, blocked=False)
                    continue
                try:
                    due_dt = dt.datetime.fromisoformat(rem_due_raw)
                    if due_dt.tzinfo is None:
                        due_dt = due_dt.astimezone()
                    rem_id = self.pg.create_reminder(
                        title=rem_title,
                        due_at=due_dt,
                        details=str(args.get("details") or "").strip(),
                        location=str(args.get("location") or "").strip(),
                        recipient=requester_id if is_priv else "household",
                        scope=rem_scope,
                        recurrence=str(args.get("recurrence") or "none").strip().lower() or "none",
                        lead_minutes=int(args.get("lead_minutes") or 10),
                        created_by=requester_id,
                    )
                    if self.on_calendar_changed is not None:
                        try:
                            self.on_calendar_changed()
                        except Exception:
                            pass
                    res_rem = {"status": "ok", "id": rem_id, "title": rem_title, "due_at": due_dt.isoformat(), "scope": rem_scope}
                    executed.append({"tool": name, "args": args, "result": res_rem})
                    self._log_action(requester_id, channel, name, args, "ok", blocked=False)
                    when_lbl = due_dt.strftime("%d.%m o %H:%M")
                    cal_confirmations.append(f"Ustawiłem przypomnienie „{rem_title}” na {when_lbl}.")
                except Exception as exc:
                    err_txt = f"Nie udało się ustawić przypomnienia: {exc}"
                    cal_errors.append(err_txt)
                    self._log_action(requester_id, channel, name, args, f"error: {exc}", blocked=False)
                continue

            if name == "ha_get_state":
                res = self.tool_executor(name, args) if self.tool_executor else {"status": "unavailable"}
                executed.append({"tool": name, "args": args, "result": res})
                self._log_action(requester_id, channel, name, args, "ok", blocked=False)
                if isinstance(res, Mapping) and res.get("state") is not None:
                    friendly = str(res.get("friendly_name") or args.get("entity_id") or "czujnik")
                    unit = str(res.get("unit") or "").strip()
                    st_val = f"{res['state']} {unit}".strip()
                    cal_confirmations.append(f"{friendly}: {st_val}.")
                elif isinstance(res, Mapping) and res.get("error"):
                    cal_errors.append(str(res["error"]))
                continue

            res = self.tool_executor(name, args) if self.tool_executor else {"ok": True}
            executed.append({"tool": name, "args": args, "result": res})
            self._log_action(requester_id, channel, name, args, "ok", blocked=False)

        if blocked and not executed and not cal_errors:
            sents, _ = self._emit_text(REFUSAL_TEXT, on_sentence)
            return TurnResult(
                route=RouteTarget.LOCAL_HA,
                backend="policy_block",
                sentences=sents,
                blocked_tools=blocked,
                private_channel_note=private_note,
            )

        if cal_confirmations or cal_errors:
            spoken_reply = " ".join(cal_confirmations + cal_errors).strip()
            sents, has_more = self._emit_text(spoken_reply, on_sentence)
            return TurnResult(
                route=RouteTarget.LOCAL_HA,
                backend="bocian",
                sentences=sents,
                has_more=has_more,
                tool_results=executed,
                blocked_tools=blocked,
                private_channel_note=private_note,
                chime_confirm=False,
            )

        return TurnResult(
            route=RouteTarget.LOCAL_HA,
            backend="bocian",
            tool_results=executed,
            blocked_tools=blocked,
            private_channel_note=private_note,
            chime_confirm=bool(executed and not blocked),
        )

    def _handle_gemini_stream(
        self,
        *,
        route: RouteTarget,
        question: str,
        speaker_name: str,
        now_label: str,
        facts_text: str,
        has_context: bool,
        on_sentence: Callable[[str], None] | None,
        private_note: str | None,
    ) -> TurnResult:
        assert self.gemini is not None
        data_classes = {"synthesized_context"} if has_context else set()
        tok_iter = self.gemini.stream_skill(
            "gemini-voice-answer",
            {
                "context": facts_text if has_context else "brak",
                "speaker": speaker_name or "domownik",
                "now": now_label or "brak",
                "question": question,
            },
            data_classes=data_classes,
        )
        sents, has_more, signal_tail, chime_confirm = self._consume_stream(tok_iter, on_sentence)
        return TurnResult(
            route=route,
            backend="gemini",
            sentences=sents,
            has_more=has_more,
            private_channel_note=private_note,
            signal_details=signal_tail or None,
            chime_confirm=chime_confirm,
        )

    def handle_mediator_turn(
        self,
        *,
        topic: str,
        positions: str,
        question: str,
        privacy: PrivacyState,
        on_sentence: Callable[[str], None] | None = None,
    ) -> TurnResult:
        """Run `mediator-fact-check` (U6) via Tier-2 Gemini `mediator` model chain (L2-only, never L1)."""
        if privacy.private_mode or self.gemini is None or not self.gemini.api_key:
            sents, has_more = self._emit_text("Nie mogę teraz sprawdzić tego w sieci.", on_sentence)
            return TurnResult(route=RouteTarget.LOCAL_PRIVATE, backend="bocian", sentences=sents, has_more=has_more)
        try:
            data = self.gemini.run_skill(
                "mediator-fact-check",
                {"topic": topic, "positions": positions, "question": question},
                data_classes={"l2_summary"},
            )
        except Exception as exc:
            log.warning("Gemini mediator failed (%s), falling back to local Bocian", exc)
            return self._handle_local_voice_stream(
                route=RouteTarget.LOCAL_PRIVATE,
                question=question,
                speaker_name="domownik",
                privacy=privacy,
                now_label="",
                presence_label="",
                facts_text=f"Temat: {topic}\n{positions}",
                on_sentence=on_sentence,
                private_note=None,
            )
        spoken = str(data.get("spoken") or "").strip()
        sources = data.get("private_sources")
        sents, has_more = self._emit_text(spoken, on_sentence)
        return TurnResult(
            route=RouteTarget.GEMINI_WITH_CONTEXT,
            backend="gemini",
            sentences=sents,
            has_more=has_more,
            signal_details=str(sources).strip() if sources else None,
        )

    def handle_research_turn(
        self,
        *,
        requester_name: str,
        query: str,
        privacy: PrivacyState,
        l3_candidates: Iterable[L3Fact] = (),
        l2_summary: str = "",
        requester_id: str = "przemek",
        channel: str = "public",
        on_sentence: Callable[[str], None] | None = None,
    ) -> TurnResult:
        """Run `web-research-brief` via Tier-2 Gemini `research` chain with Fail-Safe Local sensitivity gate."""
        allowed_facts, private_note = filter_l3_facts(
            l3_candidates, privacy, channel=channel, requester_id=requester_id
        )
        facts_text = self._format_facts(allowed_facts, l2_summary, private_note)
        if privacy.private_mode or has_sensitive_context(allowed_facts) or self.gemini is None or not self.gemini.api_key:
            return self._handle_local_voice_stream(
                route=RouteTarget.LOCAL_PRIVATE,
                question=query,
                speaker_name=requester_name,
                privacy=privacy,
                now_label="",
                presence_label="",
                facts_text=facts_text,
                on_sentence=on_sentence,
                private_note=private_note,
            )
        try:
            data = self.gemini.run_skill(
                "web-research-brief",
                {"requester": requester_name, "context": facts_text, "query": query},
                data_classes={"synthesized_context"} if (allowed_facts or l2_summary) else set(),
            )
        except Exception as exc:
            log.warning("Gemini research failed (%s), falling back to local Bocian", exc)
            return self._handle_local_voice_stream(
                route=RouteTarget.LOCAL_PRIVATE,
                question=query,
                speaker_name=requester_name,
                privacy=privacy,
                now_label="",
                presence_label="",
                facts_text=facts_text,
                on_sentence=on_sentence,
                private_note=private_note,
            )
        spoken = str(data.get("spoken") or "").strip()
        details = str(data.get("signal_details") or "").strip() or None
        sents, has_more = self._emit_text(spoken, on_sentence)
        return TurnResult(
            route=RouteTarget.GEMINI_WITH_CONTEXT,
            backend="gemini",
            sentences=sents,
            has_more=has_more,
            private_channel_note=private_note,
            signal_details=details,
        )

    def _handle_local_voice_stream(
        self,
        *,
        route: RouteTarget,
        question: str,
        speaker_name: str,
        privacy: PrivacyState,
        now_label: str,
        presence_label: str,
        facts_text: str,
        on_sentence: Callable[[str], None] | None,
        private_note: str | None,
    ) -> TurnResult:
        sys_prompt = prompt_loader.load_text("system", "local-voice")[1]
        turn_frag = prompt_loader.load_text("fragments", "turn-context")[1]
        user_prompt = prompt_loader.render(
            turn_frag,
            {
                "facts": facts_text or "brak",
                "speaker": speaker_name,
                "now": now_label,
                "presence": presence_label,
                "house_mode": privacy.mode.value,
                "mode_rules": private_note or "",
                "question": question,
            },
        )
        body = {
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "max_tokens": 200,
            "temperature": 0.2,
            "top_p": 1.0,
            "top_k": 0,
            "min_p": 0.1,
            "cache_prompt": True,
            "id_slot": 0,  # Pin local-voice to KV-cache Slot 0 so HA tools (Slot 1) never evict system prompt!
        }
        tok_iter = stream_openai_sse(self.local_llm.urls["continuous"], body, ca_file=self.local_llm.ca_file)
        sents, has_more, signal_tail, chime_confirm = self._consume_stream(tok_iter, on_sentence)
        return TurnResult(
            route=route,
            backend="bocian",
            sentences=sents,
            has_more=has_more,
            private_channel_note=private_note,
            signal_details=signal_tail or None,
            chime_confirm=chime_confirm,
        )

    def _consume_stream(
        self,
        tok_iter: Iterable[str],
        on_sentence: Callable[[str], None] | None,
    ) -> tuple[list[str], bool, str, bool]:
        chunker = SentenceChunker(max_sentences=3)
        sents: list[str] = []
        for tok in tok_iter:
            for sent in chunker.feed(tok):
                sents.append(sent)
                if on_sentence is not None:
                    on_sentence(sent)
            if chunker.stopped and not chunker.in_signal_tail:
                break
        for sent in chunker.flush():
            sents.append(sent)
            if on_sentence is not None:
                on_sentence(sent)
        return sents, chunker.has_more, chunker.signal_tail.strip(), chunker.chime_confirm

    def _emit_text(
        self,
        text: str,
        on_sentence: Callable[[str], None] | None,
    ) -> tuple[list[str], bool]:
        sents, has_more, _tail, _chime = self._consume_stream([text], on_sentence)
        return sents, has_more

    def _log_action(
        self,
        requester_id: str,
        channel: str,
        tool: str,
        args: Mapping[str, Any],
        result: str,
        *,
        blocked: bool,
    ) -> None:
        if self.pg is not None:
            self.pg.log_action(
                requester_person_id=requester_id,
                channel=channel,
                tool=tool,
                params_redacted=args,
                result=result,
                blocked=blocked,
            )

    @staticmethod
    def _format_facts(
        facts: list[L3Fact],
        l2_summary: str,
        private_note: str | None,
        *,
        historical_l2: Sequence[Mapping[str, Any]] = (),
        chat_messages: Sequence[Mapping[str, Any]] = (),
        message_digests: Sequence[Mapping[str, Any]] = (),
        agenda_items: Sequence[Mapping[str, Any]] = (),
        kg_relations: Sequence[Mapping[str, Any]] = (),
        domain_context: Sequence[Mapping[str, Any]] = (),
        recent_l1: Sequence[Mapping[str, Any]] = (),
        daily_agenda_query: bool = False,
        household_roster: str = "",
        max_chat_messages: int = 4,
        max_chat_body_chars: int = 260,
        max_chat_total_chars: int = 1100,
    ) -> str:
        lines: list[str] = []
        if household_roster:
            lines.append(_clip_text(household_roster, 260))
        if domain_context:
            dom_chunks: list[str] = []
            budget = 2400
            for item in domain_context[:4]:
                if not isinstance(item, Mapping):
                    continue
                txt = sanitize_untrusted(str(item.get("text") or item.get("content") or "")).strip()
                if not txt:
                    continue
                ttl = sanitize_untrusted(str(item.get("title") or item.get("kind") or "Dane"))
                block = f"### {ttl}\n{txt}"
                if len(block) > budget:
                    block = block[: max(180, budget - 1)].rstrip() + "…"
                dom_chunks.append(block)
                budget -= len(block)
                if budget <= 120:
                    break
            if dom_chunks:
                lines.append('<data source="live_databases">')
                lines.extend(dom_chunks)
                lines.append("</data>")
        if kg_relations:
            lines.append("Powiązania (graf wiedzy):")
            for rel in kg_relations[:6]:
                sub = _clip_text(sanitize_untrusted(str(rel.get("subject") or "")), 60)
                pred = _clip_text(sanitize_untrusted(str(rel.get("predicate") or "")), 80)
                obj = _clip_text(sanitize_untrusted(str(rel.get("object") or "")), 60)
                if sub and pred and obj:
                    lines.append(f"- {sub} -> {pred} -> {obj}")
        if agenda_items:
            lines.append("Kalendarz i przypomnienia (najbliższe):")
            for item in agenda_items[:12]:
                kind_lbl = (
                    f"kalendarz: {item.get('calendar_name')}"
                    if item.get("kind") == "calendar" and item.get("calendar_name")
                    else ("kalendarz" if item.get("kind") == "calendar" else "przypomnienie")
                )
                when_h = sanitize_untrusted(str(item.get("when_human") or "")).strip()
                when_raw = sanitize_untrusted(str(item.get("when") or "")).strip()
                when = f"{when_h} ({when_raw[:10]})" if (when_h and when_raw) else (when_h or when_raw)
                title = _clip_text(sanitize_untrusted(str(item.get("title") or "")), 160)
                loc = _clip_text(sanitize_untrusted(str(item.get("location") or "")), 80)
                det = _clip_text(sanitize_untrusted(str(item.get("details") or "")), 140)
                concerns_lbl = sanitize_untrusted(str(item.get("concerns_label") or "")).strip()
                who_seg = f" | dotyczy: {concerns_lbl}" if concerns_lbl else ""
                head = f"[{when} | {kind_lbl}{who_seg}]" if when else f"[{kind_lbl}{who_seg}]"
                suffix = f" ({loc})" if loc else ""
                if det and det.lower() != title.lower():
                    suffix += f" — {det}"
                lines.append(f"- {head} {title}{suffix}")
        if l2_summary:
            lines.append(f"Bieżąca rozmowa: {_clip_text(l2_summary, 320)}")
        if historical_l2:
            lines.append("Powiązane archiwalne wątki rozmów (L2):")
            for item in historical_l2[:4]:
                day = str(item.get("updated_at") or "")[:10]
                z = sanitize_untrusted(str(item.get("zone") or "dom"))
                topic = _clip_text(sanitize_untrusted(str(item.get("topic") or "wątek")), 100)
                summ = _clip_text(sanitize_untrusted(str(item.get("summary") or "")), 240)
                head = f"[{day} | {z}]" if day else f"[{z}]"
                lines.append(f"- {head} {topic}: {summ}" if summ else f"- {head} {topic}")
        has_expenses_domain = any(
            isinstance(item, Mapping) and str(item.get("kind") or "") == "expenses_ledger"
            for item in (domain_context or ())
        )
        eff_facts = (
            [f for f in facts if str(getattr(f, "category", "") or "").lower() != "finance"]
            if has_expenses_domain
            else facts
        )
        for f in eff_facts[:6]:
            src_tag = f"[{f.source_date}] " if getattr(f, "source_date", None) else ""
            lines.append(f"- {src_tag}{_clip_text(f.content, 260)}")
        if message_digests:
            lines.append("Streszczenia ostatnich wiadomości z komunikatorów:")
            for d in message_digests[:5]:
                plat = sanitize_untrusted(str(d.get("platform") or "czat"))
                cname = _clip_text(sanitize_untrusted(str(d.get("chat_name") or "")), 60)
                summ = _clip_text(sanitize_untrusted(str(d.get("summary") or "")), 220)
                d_day = str(d.get("source_latest_at") or d.get("created_at") or "")[:10]
                due = f" [termin: {sanitize_untrusted(str(d['deadline']))}]" if d.get("deadline") else ""
                head = f"[{d_day} | {plat} / {cname}]" if d_day else f"[{plat} / {cname}]"
                lines.append(f"- {head} {summ}{due}")
        if daily_agenda_query and not agenda_items and not message_digests and not facts and not domain_context:
            lines.append("Plan na dziś (kalendarz, przypomnienia, pilne wiadomości): brak zaplanowanych wydarzeń ani pilnych zadań.")
        if recent_l1:
            l1_lines: list[str] = []
            for utt in recent_l1[:8]:
                t_s = str(utt.get("ts") or "")[:16].replace("T", " ")
                z_s = sanitize_untrusted(str(utt.get("zone") or "dom"))
                sp_s = sanitize_untrusted(str(utt.get("speaker") or "?"))
                body = _clip_text(sanitize_untrusted(str(utt.get("text") or "")), 220)
                if body:
                    l1_lines.append(f"[{t_s} | {z_s}] {sp_s}: {body}")
            if l1_lines:
                lines.append('<data source="recent_l1_transcripts">')
                lines.extend(l1_lines)
                lines.append("</data>")
        if chat_messages:
            msg_lines: list[str] = []
            used_chars = 0
            for m in chat_messages[:max_chat_messages]:
                plat = sanitize_untrusted(str(m.get("platform") or "czat"))
                cname = _clip_text(sanitize_untrusted(str(m.get("chat_name") or "")), 60)
                sender = _clip_text(sanitize_untrusted(str(m.get("sender_name") or "?")), 60)
                sent_at = str(m.get("sent_at") or "")[:16].replace("T", " ")
                body = _clip_text(sanitize_untrusted(str(m.get("content") or "")), max_chat_body_chars)
                entry = f"[{sent_at} | {plat} / {cname}] {sender}: {body}"
                if msg_lines and used_chars + len(entry) > max_chat_total_chars:
                    break
                msg_lines.append(entry)
                used_chars += len(entry)
            if msg_lines:
                lines.append('<data source="messages_archive">')
                lines.extend(msg_lines)
                lines.append("</data>")
        if private_note:
            lines.append(private_note)
        return "\n".join(lines) if lines else "brak"
