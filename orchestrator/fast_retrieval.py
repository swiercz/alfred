"""Unified hierarchical memory retrieval engine: T0 Pre-Gate -> T1 KG -> T2 L3/Agenda -> T3 L2 -> T4 L1/Archive.

Shared by BOTH `admin_server.py` (Admin Web Chat) and `voice_worker.py` (24/7 Voice Pipeline) so both
paths have identical latency optimizations, early-stop escalation, and Fail-Safe privacy guarantees.
"""

from __future__ import annotations

import concurrent.futures
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

from .classifier import (
    _FAST_NON_PAST_HA_RE,
    _HARD_LOCAL_HA_RE,
    _PAST_RECALL_LEXICAL_RE,
    PastRecallDecision,
    RouteDecision,
    RouteTarget,
    agenda_horizon_days,
    has_explicit_chat_cue,
    is_daily_agenda_query,
    is_math_calculation_query,
    needs_chat_archive_lookup,
)
from .household_ledger import ExpenseManager, ShoppingListManager
from .memory_cache import (
    _CORE_HOUSEHOLD_NAMES,
    HotMemoryCache,
    KGMatchResult,
    _fold_pl,
    normalize_query_key,
)
from .privacy import L3Fact, PrivacyState, allowed_scopes_for_turn, filter_l3_facts
from .router import classify_query, needs_past_l2
from .turn_handler import collect_agenda_items, filter_l3_for_daily_agenda

log = logging.getLogger("alfred.fast_retrieval")

_FAST_F16_CMD_RE = re.compile(
    r"^\s*(?:alfred(?:zie)?[\s,]*)?(?:zapomnij(?:\s+to|\s+ostatni[ąae]\s+(?:minut[ęe]|chwil[ęe]|zdanie|rozmow[ęe]))?|"
    r"skasuj\s+ostatni[ąae]\s+(?:minut[ęe]|zdanie)|(?:włącz\s+|wyłącz\s+)?tryb\s+prywatny|koniec\s+trybu\s+prywatnego)\s*[\.!\?]*$",
    re.IGNORECASE,
)

_VERBATIM_QUOTE_RE = re.compile(
    r"\b(dokładnie\s+(?:powiedział|mówił|pisał|napisał|brzmiał)|dosłowni\w*|zacytuj|cytat\w*|słowo\s+w\s+słowo)\b",
    re.IGNORECASE,
)

_DETAIL_ELABORATION_RE = re.compile(
    r"\b(opowiedz(?:\s+coś|\s+więcej)?\s+o|powiedz\s+(?:coś\s+)?więcej\s+o|co\s+wiesz\s+o|szczegół\w*\s+(?:o|na\s+temat|w\s+sprawie)|jak\s+wygląda\w*\s+sprawa)\b",
    re.IGNORECASE,
)

_SHOPPING_READ_RE = re.compile(
    r"\b(list[aęy]\s+zakup\w*|co\s+(?:mam|mamy|jest)?\s*(?:do\s+)?kupi[ćc]|na\s+li[śs]cie\s+zakup\w*|zakupy\s+do\s+zrobienia|czego\s+brakuje|piln\w*\s+zakup\w*|czy\s+(?:mam|mamy)\s+\w+\s+na\s+li[śs]cie)\b",
    re.IGNORECASE,
)
_EXPENSE_READ_RE = re.compile(
    r"(?:"
    r"\b(?:wydat(?:ek|ki|k[óo]w)|ile\s+(?:wydali[śs]my|wyda[łl](?:em|am|a)?|zap[łl]ac\w*|kosztuj\w*|kosztowa[łl]\w*|wynosi\w*|posz[łl]o)|"
    r"kto\s+ile\s+(?:wyda[łl]|zap[łl]aci[łl])|rozliczeni\w*|po\s+po[łl]owie|50\s*/\s*50|win(?:ien|na|ny)|"
    r"bud[żz]et\w*|sta[łl]e\s+op[łl]at\w*|rachun(?:ek|ki|k[óo]w)|faktur\w*|subskrypcj\w*|abonament\w*|paragon\w*|"
    r"czynsz\w*|kiedy\s+p[łl]acimy|pojazd\w*|przegl[ąa]d\w*\s+techn|ubezpieczeni\w*\s+(?:oc|ac|samoch|aut|motocykl)|"
    r"zatankowali[śs]my|zatankowa[łl]\w*|tankowali[śs]my|tankowa[łl]\w*|litr[óo]w\s+paliw\w*)\b"
    r"|\b(?:ile|za\s+ile|jak\s+du[żz]o)\b.{0,55}\b(?:kupili[śs]my|kupi[łl](?:em|am|a)?|kupowali[śs]my|kupowa[łl]\w*|wydali[śs]my|wyda[łl]\w*|zjedli[śs]my|wypili[śs]my|zu[żz]yli[śs]my|zatankow\w*|tankow\w*)\b"
    r"|\b(?:kiedy\s+(?:ostatnio\s+)?|co\s+|czy\s+(?:ostatnio\s+)?|gdzie\s+)(?:kupili[śs]my|kupi[łl](?:em|am|a)?|kupowali[śs]my|zatankow\w*)\b"
    r"|\b(?:w\s+(?:lidlu|biedronce|[żz]abce|auchan|kaufland\w*|carrefour\w*|rossmann\w*|orlen\w*|dino|ikei|allegro))\b"
    r")",
    re.IGNORECASE,
)
_INTERROGATIVE_PREFIX_RE = re.compile(
    r"^\s*(?:[a-zA-ZąćęłńóśźżĄĆĘŁŃÓŚŹŻ]{3,12}[\s,]+)?(?:ile|za\s+ile|kiedy|co|czy|jakie|jaki|jaka|gdzie|kto|jak\s+du[żz]o|jak\s+cz[ęe]sto)\b",
    re.IGNORECASE,
)
_EXPLICIT_WRITE_VERB_RE = re.compile(
    r"\b(dodaj|dopisz|wpisz|zanotuj|zapisz|skre[śs]l|odhacz|usu[ńn]|przypomnij\s+mi|ustaw\s+przypomnieni\w*|dodaj\s+przypomnieni\w*)\b",
    re.IGNORECASE,
)
_LEDGER_ACTION_RE = re.compile(
    r"(?:"
    r"\b(dodaj|dopisz|wpisz|zanotuj|zapisz|skre[śs]l|odhacz|usu[ńn]|kupili[śs]my|kupi[łl](?:em|am|a))\b.{0,50}\b(list[aęy]\s+zakup|zakup\w*|wydatek|wydatki|rachunek|op[łl]at[ęe]|paragon\w*)\b"
    r"|\b(wyda[łl](?:em|am|a)|zap[łl]aci[łl](?:em|am|a))\s+\d+"
    r"|\b(kupili[śs]my|kupi[łl](?:em|am|a))\b.{0,35}\bza\s+\d+"
    r"|\b(sko[ńn]czy[łl][ao]?\s+si[ęe]|brakuje)\s+\w+"
    r"|\b(odhacz|skre[śs]l)\s+\w+"
    r"|\b(przypomnij\s+mi|ustaw\s+przypomnieni\w*|dodaj\s+przypomnieni\w*)\b"
    r")",
    re.IGNORECASE,
)
_CONTACT_QUERY_RE = re.compile(
    r"\b(numer\s+(?:telefonu|tel\.?|do)|jaki\s+(?:ma\s+)?numer|telefon\s+do|kontakt\s+do|kim\s+jest|kto\s+to\s+jest)\b",
    re.IGNORECASE,
)
_SENTIMENT_QUERY_RE = re.compile(
    r"\b(atmosfer[aęy]|nastr[óo]j\w*|sentyment\w*|napi[ęe](?:ci[ae]|t[aey])|k[łl][óo]tni\w*|jak\s+si[ęe]\s+dogadujemy|relacj[ae]\s+w\s+domu)\b",
    re.IGNORECASE,
)
_RECENT_L1_CUE_RE = re.compile(
    r"\b(przed\s+chwil[aą]|chwil[ęe]\s+temu|w[łl]a[śs]nie\s+(?:m[óo]wi[łl]|powiedzia[łl])|co\s+(?:teraz|przed\s+chwil[aą]|dzisiaj)\s+(?:m[óo]wi[łl]|rozmawiali[śs]my|ustalili[śs]my))\b",
    re.IGNORECASE,
)


@dataclass
class RetrievalBundle:
    """Complete context bundle + detailed escalation telemetry returned by `FastMemoryRetriever.retrieve()`."""

    pre_decision: RouteDecision
    query_embedding: list[float] | None = None
    allowed_scopes: list[str] = field(default_factory=list)

    # T1: Knowledge Graph
    kg_entities: list[dict[str, Any]] = field(default_factory=list)
    kg_relations: list[dict[str, Any]] = field(default_factory=list)
    kg_linked_l3_ids: list[int] = field(default_factory=list)
    kg_linked_l2_ids: list[str] = field(default_factory=list)

    # T2: Hot L3 + Agenda
    raw_l3: list[L3Fact] = field(default_factory=list)
    eff_allowed_l3: list[L3Fact] = field(default_factory=list)
    public_allowed_l3: list[L3Fact] = field(default_factory=list)
    l3_withheld: list[L3Fact] = field(default_factory=list)
    vault_used: bool = False
    vault_withheld: bool = False
    agenda_items: list[dict[str, Any]] = field(default_factory=list)
    daily_agenda_query: bool = False
    household_roster: str = ""

    # T3: L2 Active + Historical
    active_l2_session_id: str | None = None
    l2_summary: str = ""
    past_l2_decision: PastRecallDecision = field(default_factory=lambda: PastRecallDecision(False, 0.0, "skipped"))
    historical_l2: list[dict[str, Any]] = field(default_factory=list)

    # T4: Raw L1 / Chat Archive + Digests + Structured Live Domain Context
    chat_messages: list[dict[str, Any]] = field(default_factory=list)
    message_digests: list[dict[str, Any]] = field(default_factory=list)
    recent_l1: list[dict[str, Any]] = field(default_factory=list)
    domain_context: list[dict[str, Any]] = field(default_factory=list)

    # Escalation & Cache Telemetry
    max_tier_reached: str = "T0"
    stopped_early: bool = False
    stop_reason: str = ""
    cache_hits: dict[str, bool] = field(default_factory=dict)
    timings_ms: dict[str, float] = field(default_factory=dict)


class FastMemoryRetriever:
    """Hierarchical progressive memory retriever (`Redis RAM -> KG -> L3 -> L2 -> L1/Archive`)."""

    def __init__(
        self,
        *,
        pg: Any = None,
        cache: HotMemoryCache | None = None,
        embedder: Any = None,
        calendar: Any = None,
        max_workers: int = 2,
    ) -> None:
        self.pg = pg
        self.cache = cache or HotMemoryCache(pg=pg)
        self.embedder = embedder
        self.calendar = calendar
        self._pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=max(2, int(max_workers)),
            thread_name_prefix="alfred-ret",
        )

    def retrieve(
        self,
        *,
        question: str,
        zone: str,
        requester_id: str,
        channel: str,
        privacy: PrivacyState,
        cloud_available: bool,
        person_registry: Any = None,
        calendar: Any = None,
        active_l2_provider: Callable[[str], str] | None = None,
        active_l2_session_provider: Callable[[str], str | None] | None = None,
    ) -> RetrievalBundle:
        """Execute strict hierarchical escalation T0 -> T1 -> T2 -> T3 -> T4 with early stop."""
        q = (question or "").strip()
        allowed_scopes = list(allowed_scopes_for_turn(privacy, channel=channel, requester_id=requester_id))
        cal = calendar if calendar is not None else self.calendar

        timings: dict[str, float] = {
            "redis_mget_ms": 0.0,
            "kg_lookup_ms": 0.0,
            "embed_ms": 0.0,
            "router_ms": 0.0,
            "l3_search_ms": 0.0,
            "past_l2_gate_ms": 0.0,
            "l2_ms": 0.0,
            "archive_ms": 0.0,
            "context_fetch_ms": 0.0,
        }
        cache_hits: dict[str, bool] = {
            "redis_ok": False,
            "qemb": False,
            "kg": False,
            "l3": False,
            "agenda": False,
            "l2_active": False,
        }

        # ------------------------------------------------------------------
        # T0: Instant Deterministic Privacy Commands & High-Confidence HA Bypass
        #     (0 ms ONNX, 0 ms Redis, 0 ms PG, 0 ms KG!)
        # ------------------------------------------------------------------
        if _FAST_F16_CMD_RE.match(q):
            dec = RouteDecision(RouteTarget.LOCAL_PRIVATE, "hard privacy command", needs_house_context=False, allow_cloud=False)
            return RetrievalBundle(
                pre_decision=dec,
                allowed_scopes=allowed_scopes,
                max_tier_reached="T0_FAST_CMD",
                stopped_early=True,
                stop_reason="f16_privacy_command",
                cache_hits=cache_hits,
                timings_ms=timings,
            )

        # Pure arithmetic/math queries ("To jest 1234 razy 4565."): 0 ms ONNX, 0 ms PG, 0 false L3 hits!
        if is_math_calculation_query(q):
            t_rt0 = time.perf_counter()
            math_dec = classify_query(
                q,
                private_mode=privacy.private_mode,
                cloud_available=cloud_available,
            )
            timings["router_ms"] = round((time.perf_counter() - t_rt0) * 1000, 2)
            return RetrievalBundle(
                pre_decision=math_dec,
                allowed_scopes=allowed_scopes,
                max_tier_reached="T0_FAST_MATH",
                stopped_early=True,
                stop_reason="pure_math_bypass",
                cache_hits=cache_hits,
                timings_ms=timings,
            )

        is_agenda = is_daily_agenda_query(q)
        is_interrogative_read = bool(_INTERROGATIVE_PREFIX_RE.search(q)) and not bool(_EXPLICIT_WRITE_VERB_RE.search(q))
        is_ledger_action = bool(_LEDGER_ACTION_RE.search(q)) and not is_interrogative_read
        is_shopping_read = bool(_SHOPPING_READ_RE.search(q)) and not is_ledger_action
        is_pantry_query = bool(
            re.search(
                r"\b(?:spizarni\w*|koncz\w*\s+sie|skoncz\w*\s+sie|zapas\w*|starczy|kiedy\s+kup\w*|"
                r"czy\s+mamy\s+jeszcze|brakuje\s+w\s+domu|zuzyci\w*|wyjazd\w*)\b",
                q,
                re.IGNORECASE,
            )
        ) and not is_ledger_action
        is_expense_read = bool(_EXPENSE_READ_RE.search(q)) and not is_ledger_action
        is_contact_query = bool(_CONTACT_QUERY_RE.search(q))
        is_sentiment_query = bool(_SENTIMENT_QUERY_RE.search(q))
        explicit_chat = has_explicit_chat_cue(q)
        explicit_verbatim = bool(_VERBATIM_QUOTE_RE.search(q))
        wants_recent_l1 = bool(_RECENT_L1_CUE_RE.search(q))

        if is_ledger_action:
            t_rt0 = time.perf_counter()
            ha_dec = RouteDecision(RouteTarget.LOCAL_HA, "shopping/expense/reminder action", needs_house_context=False, allow_cloud=False)
            timings["router_ms"] = round((time.perf_counter() - t_rt0) * 1000, 2)
            return RetrievalBundle(
                pre_decision=ha_dec,
                allowed_scopes=allowed_scopes,
                max_tier_reached="T0_FAST_HA",
                stopped_early=True,
                stop_reason="ledger_action_bypass",
                cache_hits=cache_hits,
                timings_ms=timings,
            )

        # ------------------------------------------------------------------
        # T0b: Direct Ledger Fast-Path (<120 ms total!) for clean factual purchase/receipt/category/store/fuel lookups.
        # Skips ONNX E5 embedding (~100-500ms), L3 vector search (~110ms), AND Bocian LLM prefill (~14,000ms)!
        # Strictly enforces privacy `allowed_scopes` and falls through seamlessly on complex/unmatched queries.
        # ------------------------------------------------------------------
        if (
            is_expense_read
            and allowed_scopes
            and self.pg is not None
            and hasattr(self.pg, "_tx")
            and not is_agenda
            and not is_shopping_read
            and not is_pantry_query
            and not is_contact_query
            and not is_sentiment_query
            and not explicit_chat
            and not explicit_verbatim
            and not wants_recent_l1
            and not _PAST_RECALL_LEXICAL_RE.search(q)
            and ExpenseManager.is_direct_purchase_query(q)
        ):
            t_ld0 = time.perf_counter()
            try:
                em_fast = ExpenseManager(self.pg)
                q_res = em_fast.query_purchase_items(query=q, allowed_scopes=allowed_scopes)
                if q_res and q_res.get("mode") in ("items", "category", "fuel", "merchant"):
                    direct_ans = em_fast.build_direct_voice_answer(q, q_res)
                    if direct_ans:
                        ctx_txt = em_fast.format_targeted_result_for_llm(q_res, fallback_label=q)
                        has_priv = any(s.startswith("PRIVATE:") for s in allowed_scopes)
                        syn_scope = f"PRIVATE:{requester_id}" if has_priv else "HOUSEHOLD"
                        timings["context_fetch_ms"] = round((time.perf_counter() - t_ld0) * 1000, 2)
                        fast_dec = RouteDecision(
                            target=RouteTarget.LOCAL_PRIVATE,
                            reason=f"ledger_direct_fastpath ({q_res.get('mode')}:{q_res.get('target_label') or ''})",
                            needs_house_context=True,
                            allow_cloud=False,
                            confidence=0.98,
                        )
                        return RetrievalBundle(
                            pre_decision=fast_dec,
                            allowed_scopes=allowed_scopes,
                            domain_context=[
                                {
                                    "kind": "expenses_ledger",
                                    "title": "Wydatki, rachunki i paragony",
                                    "scope": syn_scope,
                                    "category": "finance",
                                    "strict_local": True,
                                    "text": ctx_txt,
                                    "direct_answer": direct_ans,
                                }
                            ],
                            vault_used=has_priv,
                            max_tier_reached="T0_LEDGER_DIRECT",
                            stopped_early=True,
                            stop_reason="ledger_direct_fastpath",
                            cache_hits=cache_hits,
                            timings_ms=timings,
                        )
            except Exception as exc:
                log.debug("T0 ledger direct fast-path skipped: %s", exc)

        if (
            not is_agenda
            and not is_shopping_read
            and not is_pantry_query
            and not is_expense_read
            and not is_contact_query
            and not is_sentiment_query
            and not explicit_chat
            and not explicit_verbatim
            and not wants_recent_l1
            and not _PAST_RECALL_LEXICAL_RE.search(q)
        ):
            t_rt0 = time.perf_counter()
            if _HARD_LOCAL_HA_RE.search(q):
                ha_dec = RouteDecision(RouteTarget.LOCAL_HA, "hard HA safety rule", needs_house_context=False, allow_cloud=False)
                timings["router_ms"] = round((time.perf_counter() - t_rt0) * 1000, 2)
                return RetrievalBundle(
                    pre_decision=ha_dec,
                    allowed_scopes=allowed_scopes,
                    max_tier_reached="T0_FAST_HA",
                    stopped_early=True,
                    stop_reason="hard_ha_bypass",
                    cache_hits=cache_hits,
                    timings_ms=timings,
                )
            # Fast lexical-only HA pre-check (~0.15 ms) avoids 50 ms ONNX wait on obvious light/blinds/shopping commands
            from .router import get_default_classifier  # noqa: PLC0415

            lex_probs = get_default_classifier()._predict_lexical(q)
            ha_p = lex_probs.get(RouteTarget.LOCAL_HA.value, 0.0)
            if ha_p >= 0.90:
                ha_dec = RouteDecision(
                    RouteTarget.LOCAL_HA,
                    f"fast HA bypass (lexical LOCAL_HA={ha_p:.2f})",
                    needs_house_context=False,
                    allow_cloud=False,
                    confidence=ha_p,
                    probabilities=lex_probs,
                )
                timings["router_ms"] = round((time.perf_counter() - t_rt0) * 1000, 2)
                return RetrievalBundle(
                    pre_decision=ha_dec,
                    allowed_scopes=allowed_scopes,
                    max_tier_reached="T0_FAST_HA",
                    stopped_early=True,
                    stop_reason="lexical_ha_bypass",
                    cache_hits=cache_hits,
                    timings_ms=timings,
                )

        # ------------------------------------------------------------------
        # Single Redis MGET (~0.3 ms) + Parallel ONNX E5 Embedding & T1 KG Lookup
        # ------------------------------------------------------------------
        q_key = normalize_query_key(q)
        peek = self.cache.peek_turn(zone=zone, query_key=q_key)
        timings["redis_mget_ms"] = peek.redis_mget_ms
        cache_hits["redis_ok"] = peek.redis_ok
        cache_hits["qemb"] = peek.qemb_hit
        cache_hits["l2_active"] = peek.active_l2_hit

        q_emb: list[float] | None = peek.cached_qemb
        emb_future: concurrent.futures.Future | None = None
        t_emb0 = time.perf_counter()
        if q_emb is None and self.embedder is not None:
            emb_future = self._pool.submit(self.embedder.embed_query, q)

        # T1: Knowledge Graph lookup in RAM/Redis runs IN PARALLEL while E5 is computing!
        t_kg0 = time.perf_counter()
        kg_idx, kg_hit = self.cache.get_kg_index(version_hint=peek.versions.get("kg") if peek.redis_ok else None)
        cache_hits["kg"] = kg_hit
        kg_match = (
            kg_idx.match_query(q, allowed_scopes=allowed_scopes)
            if allowed_scopes
            else KGMatchResult()
        )
        timings["kg_lookup_ms"] = round((time.perf_counter() - t_kg0) * 1000, 2)

        # Warm/load L3 RAM index in parallel with remaining E5 time (if not already in RAM)
        l3_idx, l3_hit = self.cache.get_l3_index(version_hint=peek.versions.get("l3") if peek.redis_ok else None)
        cache_hits["l3"] = l3_hit

        if emb_future is not None:
            try:
                q_emb = list(emb_future.result())
                self.cache.store_query_embedding(q_key, q_emb)
            except Exception as exc:
                log.debug("FastMemoryRetriever embed failed: %s", exc)
                q_emb = None
            timings["embed_ms"] = round((time.perf_counter() - t_emb0) * 1000, 2)

        # ------------------------------------------------------------------
        # Hybrid Semantic+Lexical Routing (<0.5 ms reusing E5 vector)
        # ------------------------------------------------------------------
        t_rt0 = time.perf_counter()
        pre_decision = classify_query(
            q,
            private_mode=privacy.private_mode,
            cloud_available=cloud_available,
            query_embedding=q_emb,
        )
        timings["router_ms"] = round((time.perf_counter() - t_rt0) * 1000, 2)

        if pre_decision.target == RouteTarget.LOCAL_HA:
            # Structural domain/agenda guard: never drop explicit agenda, shopping/expense/contact/sentiment reads
            # or matched non-core KG memory into T0_FAST_HA!
            has_ha_verb = bool(_FAST_NON_PAST_HA_RE.search(q) or _HARD_LOCAL_HA_RE.search(q))
            if (is_agenda or is_shopping_read or is_expense_read or is_contact_query or is_sentiment_query) and not has_ha_verb:
                use_local = (
                    is_expense_read
                    or is_contact_query
                    or is_sentiment_query
                    or kg_match.has_private
                    or privacy.private_mode
                    or not cloud_available
                )
                pre_decision = RouteDecision(
                    target=RouteTarget.LOCAL_PRIVATE if use_local else RouteTarget.GEMINI_WITH_CONTEXT,
                    reason="domain_or_agenda_override_ha",
                    needs_house_context=True,
                    allow_cloud=not use_local,
                    confidence=pre_decision.confidence,
                    probabilities=pre_decision.probabilities,
                    needs_background_label=True,
                )
            else:
                non_core_kg = [
                    e for e in kg_match.entities if _fold_pl(str(e.get("name") or "")) not in _CORE_HOUSEHOLD_NAMES
                ]
                if non_core_kg and not has_ha_verb and pre_decision.confidence < 0.72:
                    ent_label = str(non_core_kg[0].get("name") or "")
                    use_local = kg_match.has_private or privacy.private_mode or not cloud_available
                    pre_decision = RouteDecision(
                        target=RouteTarget.LOCAL_PRIVATE if use_local else RouteTarget.GEMINI_WITH_CONTEXT,
                        reason=(
                            f"kg_override_low_conf_ha (entity={ent_label!r}, "
                            f"ha_conf={pre_decision.confidence:.2f})"
                        ),
                        needs_house_context=True,
                        allow_cloud=not use_local,
                        confidence=pre_decision.confidence,
                        probabilities=pre_decision.probabilities,
                        needs_background_label=True,
                    )
                else:
                    return RetrievalBundle(
                        pre_decision=pre_decision,
                        query_embedding=q_emb,
                        allowed_scopes=allowed_scopes,
                        max_tier_reached="T0_FAST_HA",
                        stopped_early=True,
                        stop_reason="semantic_ha_bypass",
                        cache_hits=cache_hits,
                        timings_ms=timings,
                    )

        t_gate0 = time.perf_counter()
        past_l2_dec = needs_past_l2(q, query_embedding=q_emb)
        timings["past_l2_gate_ms"] = round((time.perf_counter() - t_gate0) * 1000, 2)

        # ------------------------------------------------------------------
        # T2: Hot L3 (KG-guided O(1) + in-RAM numpy vector search) & Agenda Cache
        # ------------------------------------------------------------------
        t_l30 = time.perf_counter()
        is_e5 = type(self.embedder).__name__ == "OnnxE5Embedder"
        max_dist = 0.185 if is_e5 else 0.70
        raw_l3: list[L3Fact] = []
        if l3_idx is not None and l3_idx.complete:
            # 100% in-RAM hybrid search (<0.2 ms): KG pointer boost + lexical stems + numpy dot-product!
            raw_l3 = l3_idx.search_hybrid(
                q,
                query_embedding=q_emb,
                max_vector_distance=max_dist,
                limit=6,
                include_unconfirmed=True,
                boost_fact_ids=kg_match.l3_ids,
            )
        elif self.pg is not None:
            # Overflow (>5000 active L3 facts) or test mock PG without snapshot method -> pooled PG fallback
            try:
                pg_l3 = self.pg.search_memory_l3(
                    q,
                    limit=6,
                    include_unconfirmed=True,
                    query_embedding=q_emb,
                    max_vector_distance=max_dist,
                )
            except Exception as exc:
                log.debug("FastMemoryRetriever PG L3 fallback failed: %s", exc)
                pg_l3 = []
            # Prepend any KG-pointed facts found in partial cache
            seen_fids: set[int] = set()
            if l3_idx is not None and kg_match.l3_ids:
                for f in l3_idx.get_by_ids(kg_match.l3_ids, include_unconfirmed=True):
                    if f.fact_id not in seen_fids:
                        seen_fids.add(f.fact_id)
                        raw_l3.append(f)
            for f in pg_l3:
                if f.fact_id not in seen_fids:
                    seen_fids.add(f.fact_id)
                    raw_l3.append(f)
            raw_l3 = raw_l3[:6]

        if is_agenda and raw_l3:
            raw_l3 = filter_l3_for_daily_agenda(raw_l3)
        timings["l3_search_ms"] = round((time.perf_counter() - t_l30) * 1000, 2)

        # Privacy filter on L3 (without double-logging vault audit; TurnHandler performs audit)
        eff_allowed, _ = filter_l3_facts(raw_l3, privacy, channel=channel, requester_id=requester_id, on_vault_read=None)
        allowed_ids = {id(f) for f in eff_allowed}
        public_allowed = [f for f in eff_allowed if not f.scope.startswith("PRIVATE:") and "SECRET" not in f.flags]
        vault_candidates = [f for f in raw_l3 if f.scope.startswith("PRIVATE:") or "SECRET" in f.flags]
        vault_allowed = [f for f in eff_allowed if f.scope.startswith("PRIVATE:") or "SECRET" in f.flags]
        vault_used = len(vault_allowed) > 0
        vault_withheld = len(vault_candidates) > len(vault_allowed)
        l3_withheld = [f for f in raw_l3 if id(f) not in allowed_ids]

        # Public household roster (zero phones/addresses/secrets; public per user policy)
        household_roster = ""
        if person_registry is not None and (
            pre_decision.target != RouteTarget.GEMINI_GENERAL or person_registry.mentions_known_person(q)
        ):
            household_roster = person_registry.public_household_roster()

        # Inject structured Live Database Context (Shopping, Expenses/Receipts, Persons/Contacts, Sentiment)
        # Stored in dedicated `domain_context` so it is NEVER dropped via `raw_l3` nor clipped at 260 chars!
        domain_context: list[dict[str, Any]] = []
        has_priv_scope = any(s.startswith("PRIVATE:") for s in allowed_scopes)
        if allowed_scopes and self.pg is not None and hasattr(self.pg, "_tx"):
            if is_shopping_read:
                try:
                    shop_txt = ShoppingListManager(self.pg).format_for_llm_context(allowed_scopes=allowed_scopes, query=q)
                    syn_scope = f"PRIVATE:{requester_id}" if has_priv_scope else "HOUSEHOLD"
                    domain_context.append(
                        {
                            "kind": "shopping_list",
                            "title": "Lista zakupów",
                            "scope": syn_scope,
                            "category": "shopping",
                            "strict_local": syn_scope.startswith("PRIVATE:"),
                            "text": shop_txt,
                        }
                    )
                    if syn_scope.startswith("PRIVATE:"):
                        vault_used = True
                except Exception as exc:
                    log.debug("Shopping context injection skipped: %s", exc)
            if is_pantry_query or is_shopping_read:
                try:
                    from .domain_agents import REDIS_PRESENCE_FORECAST_KEY  # noqa: PLC0415
                    from .pantry_agent import PantryForecaster  # noqa: PLC0415

                    pf_data: dict[str, Any] = {}
                    r_cli = getattr(self.cache, "redis", None)
                    if r_cli is not None:
                        try:
                            raw_pf = r_cli.get(REDIS_PRESENCE_FORECAST_KEY)
                            if raw_pf:
                                pf_data = json.loads(raw_pf.decode("utf-8") if isinstance(raw_pf, (bytes, bytearray)) else str(raw_pf))
                        except Exception:
                            pf_data = {}
                    pantry_txt = PantryForecaster(self.pg).format_for_llm_context(
                        allowed_scopes=allowed_scopes,
                        query=q,
                        presence_forecast=pf_data,
                    )
                    if pantry_txt:
                        domain_context.append(
                            {
                                "kind": "pantry_forecast",
                                "title": "Prognoza spiżarni i wyjazdów",
                                "scope": "HOUSEHOLD",
                                "category": "shopping",
                                "strict_local": False,
                                "text": pantry_txt,
                            }
                        )
                except Exception as exc:
                    log.debug("Pantry forecast context injection skipped: %s", exc)
            if is_expense_read:
                try:
                    exp_txt = ExpenseManager(self.pg).format_for_llm_context(allowed_scopes=allowed_scopes, query=q)
                    syn_scope = f"PRIVATE:{requester_id}" if has_priv_scope else "HOUSEHOLD"
                    domain_context.append(
                        {
                            "kind": "expenses_ledger",
                            "title": "Wydatki, rachunki i paragony",
                            "scope": syn_scope,
                            "category": "finance",
                            "strict_local": True,
                            "text": exp_txt,
                        }
                    )
                    if syn_scope.startswith("PRIVATE:"):
                        vault_used = True
                except Exception as exc:
                    log.debug("Expense context injection skipped: %s", exc)
            if is_sentiment_query and hasattr(self.pg, "query_sentiment_quick_summary"):
                try:
                    q_days = 30 if re.search(r"\b(miesiąc|miesiącu|ostatnich\s+30)\b", q, re.IGNORECASE) else 7
                    s_sum = self.pg.query_sentiment_quick_summary(days=q_days, include_vaults=has_priv_scope)
                    s_lines = [
                        f"Analiza nastroju i atmosfery z ostatnich {s_sum['days']} dni: ton {s_sum['overall_tone']} "
                        f"(średni wynik: {s_sum['avg_score']:+.2f}, wątki: {s_sum['threads_total']}, wiadomości/wypowiedzi: {s_sum['messages_total']}).",
                        f"Rozkład wątków: pozytywne {s_sum['positive_cnt']} ({s_sum['positive_pct']}%), "
                        f"neutralne {s_sum['neutral_cnt']}, napięte/negatywne {s_sum['negative_cnt']} ({s_sum['negative_pct']}%).",
                    ]
                    if s_sum.get("trend_delta") is not None:
                        td = float(s_sum["trend_delta"])
                        s_lines.append(f"Trend względem poprzedniego okresu: {td:+.2f}.")
                    domain_context.append(
                        {
                            "kind": "sentiment_summary",
                            "title": "Analiza sentymentu i atmosfery",
                            "scope": f"PRIVATE:{requester_id}" if has_priv_scope else "HOUSEHOLD",
                            "category": "sentiment",
                            "strict_local": True,
                            "text": "\n".join(s_lines),
                        }
                    )
                except Exception as exc:
                    log.debug("Sentiment context injection skipped: %s", exc)

        # Local-only Persons / Contacts directory lookup (phones, aliases, relations, notes — NEVER sent to cloud!)
        mentioned_person_ids: list[str] = []
        if allowed_scopes:
            eff_reg = person_registry
            if is_contact_query and self.pg is not None and hasattr(self.pg, "load_persons"):
                try:
                    db_reg = self.pg.load_persons()
                    if db_reg is not None and (hasattr(db_reg, "all") and db_reg.all()):
                        eff_reg = db_reg
                except Exception:
                    pass
            if eff_reg is not None:
                q_fold = _fold_pl(q)
                matched_profiles = []
                try:
                    if hasattr(eff_reg, "all"):
                        all_profiles = list(eff_reg.all())
                    elif hasattr(eff_reg, "all_profiles"):
                        all_profiles = list(eff_reg.all_profiles())
                    else:
                        all_profiles = []
                except Exception:
                    all_profiles = []
                for prof in all_profiles:
                    cands = [
                        str(getattr(prof, "display_name", "") or ""),
                        str(getattr(prof, "person_id", "") or ""),
                        str(getattr(prof, "relation", "") or ""),
                        *list(getattr(prof, "aliases", ()) or ()),
                        *list(getattr(prof, "name_forms", ()) or ()),
                    ]
                    if any(c and len(c) >= 3 and re.search(rf"(?<![a-z0-9]){re.escape(_fold_pl(c))}(?![a-z0-9])", q_fold) for c in cands):
                        matched_profiles.append(prof)
                        pid = str(getattr(prof, "person_id", "") or "").strip().lower()
                        if pid and pid not in mentioned_person_ids:
                            mentioned_person_ids.append(pid)
                if is_contact_query or (matched_profiles and any(p.person_id not in ("przemek", "marta", "romek") for p in matched_profiles)):
                    target_profs = matched_profiles if matched_profiles else all_profiles[:12]
                    c_lines: list[str] = []
                    for p in target_profs[:10]:
                        phones = list(dict.fromkeys([x for x in [getattr(p, "phone_number", None), *(getattr(p, "phone_numbers", ()) or ())] if x]))
                        ph_s = f" | tel: {', '.join(phones)}" if phones else ""
                        al_s = f" | aliasy: {', '.join(list(p.aliases)[:4])}" if getattr(p, "aliases", None) else ""
                        nt_s = f" | notatka: {p.notes}" if getattr(p, "notes", None) else ""
                        c_lines.append(f"- {p.display_name} ({p.relation or p.person_id}){ph_s}{al_s}{nt_s}")
                    if c_lines:
                        domain_context.append(
                            {
                                "kind": "persons_directory",
                                "title": "Katalog osób i kontaktów",
                                "scope": "HOUSEHOLD",
                                "category": "contacts",
                                "strict_local": True,
                                "text": "\n".join(c_lines),
                            }
                        )

        # Pure GEMINI_GENERAL fast-stop: if 0 KG hits, 0 L3 hits, 0 domain context, not agenda, not explicit chat -> ZERO PG queries!
        if (
            pre_decision.target == RouteTarget.GEMINI_GENERAL
            and not kg_match.entities
            and not eff_allowed
            and not domain_context
            and not is_agenda
            and not explicit_chat
            and not wants_recent_l1
        ):
            return RetrievalBundle(
                pre_decision=pre_decision,
                query_embedding=q_emb,
                allowed_scopes=allowed_scopes,
                household_roster=household_roster,
                past_l2_decision=past_l2_dec,
                max_tier_reached="T1_GENERAL_FAST",
                stopped_early=True,
                stop_reason="general_no_kg_no_l3",
                cache_hits=cache_hits,
                timings_ms=timings,
            )

        t_ctx0 = time.perf_counter()
        agenda_items: list[dict[str, Any]] = []
        message_digests: list[dict[str, Any]] = []
        if is_agenda and allowed_scopes:
            h_days = agenda_horizon_days(q)
            if self.cache._r is not None:
                ag_snap, ag_hit = self.cache.get_agenda_snapshot(
                    calendar=cal,
                    version_hint=peek.versions.get("agenda") if peek.redis_ok else None,
                )
                cache_hits["agenda"] = ag_hit
                agenda_items, message_digests = self.cache.filter_agenda_from_snapshot(
                    ag_snap,
                    allowed_scopes=allowed_scopes,
                    horizon_days=h_days,
                )
            else:
                # Direct fallback when Redis is absent (e.g. isolated unit tests)
                agenda_items = collect_agenda_items(
                    pg=self.pg,
                    calendar=cal,
                    allowed_scopes=allowed_scopes,
                    horizon_days=h_days,
                )
                if self.pg is not None and hasattr(self.pg, "recent_message_digests"):
                    try:
                        message_digests = self.pg.recent_message_digests(
                            action_today_only=True,
                            days=7,
                            limit=5,
                            allowed_scopes=allowed_scopes,
                        )
                    except Exception:
                        message_digests = []

        # Active L2 summary in current zone (Redis MGET hit first -> 0 PG query!)
        l2_summary = ""
        active_l2_sid: str | None = None
        if pre_decision.target != RouteTarget.GEMINI_GENERAL and allowed_scopes:
            if peek.active_l2_hit and peek.active_l2_scope in allowed_scopes:
                l2_summary = peek.active_l2_summary
                active_l2_sid = peek.active_l2_session_id
            elif active_l2_provider is not None:
                l2_summary = active_l2_provider(zone) or ""
                active_l2_sid = active_l2_session_provider(zone) if active_l2_session_provider is not None else None
            elif self.pg is not None and hasattr(self.pg, "recent_l2_summaries"):
                try:
                    all_recent = [
                        s
                        for s in self.pg.recent_l2_summaries(hours=6, limit=8)
                        if str(s.get("scope") or "HOUSEHOLD") in allowed_scopes
                    ]
                    same_zone = [s for s in all_recent if s.get("zone") == zone]
                    chosen = same_zone[-1] if same_zone else (all_recent[-1] if (all_recent and zone == "signal") else None)
                    if chosen:
                        l2_summary = str(chosen.get("summary") or "")
                        active_l2_sid = str(chosen.get("session_id") or "") or None
                        if same_zone:
                            self.cache.set_active_l2(
                                zone=zone,
                                session_id=active_l2_sid,
                                summary=l2_summary,
                                scope=str(chosen.get("scope") or "HOUSEHOLD"),
                            )
                except Exception as exc:
                    log.debug("FastMemoryRetriever active L2 fetch failed: %s", exc)

        # ------------------------------------------------------------------
        # T3: Progressive Escalation to Historical L2 (KG-guided PK lookup FIRST!)
        # ------------------------------------------------------------------
        historical_l2: list[dict[str, Any]] = []
        max_tier = "T2_L3_CACHE"
        stopped_early = True
        stop_reason = "kg_and_l3_sufficient"

        explicit_past_lex = bool(_PAST_RECALL_LEXICAL_RE.search(q))
        explicit_elaborate = bool(_DETAIL_ELABORATION_RE.search(q))
        need_l2_escalation = bool(allowed_scopes) and (
            (
                pre_decision.target != RouteTarget.GEMINI_GENERAL
                and (
                    explicit_verbatim
                    or (past_l2_dec.triggered and (explicit_past_lex or not eff_allowed))
                )
            )
            or (bool(kg_match.l2_ids) and (not eff_allowed or explicit_elaborate) and not is_agenda)
        )
        if need_l2_escalation and self.pg is not None:
            t_l20 = time.perf_counter()
            max_tier = "T3_L2"
            excl = (active_l2_sid,) if active_l2_sid else ()
            # 1. KG-guided + L3-provenance PK lookup (~1.5 ms on pooled PG!)
            guided_l2_ids: list[str] = list(kg_match.l2_ids)
            if eff_allowed and hasattr(self.pg, "fetch_l2_ids_for_l3_facts"):
                try:
                    for sid in self.pg.fetch_l2_ids_for_l3_facts([f.fact_id for f in eff_allowed]):
                        if sid not in guided_l2_ids:
                            guided_l2_ids.append(sid)
                except Exception:
                    pass
            l2_limit = 2 if (explicit_elaborate and eff_allowed and not explicit_past_lex and not explicit_verbatim) else 4
            if guided_l2_ids and hasattr(self.pg, "fetch_l2_by_session_ids"):
                try:
                    historical_l2 = self.pg.fetch_l2_by_session_ids(
                        guided_l2_ids,
                        allowed_scopes=allowed_scopes,
                        exclude_session_ids=excl,
                        limit=l2_limit,
                    )
                except Exception as exc:
                    log.debug("FastMemoryRetriever KG-guided L2 fetch failed: %s", exc)
            # 2. Vector L2 search fallback ONLY if KG/L3 pointers yielded nothing
            if not historical_l2 and (past_l2_dec.triggered or explicit_verbatim) and hasattr(self.pg, "search_memory_l2"):
                try:
                    max_l2_dist = 0.21 if is_e5 else None
                    historical_l2 = self.pg.search_memory_l2(
                        q,
                        limit=4,
                        days=365,
                        query_embedding=q_emb,
                        max_vector_distance=max_l2_dist,
                        exclude_session_ids=excl,
                        allowed_scopes=allowed_scopes,
                    )
                except Exception as exc:
                    log.debug("FastMemoryRetriever L2 vector search failed: %s", exc)
            timings["l2_ms"] = round((time.perf_counter() - t_l20) * 1000, 2)
            stop_reason = "l2_sufficient"

        # ------------------------------------------------------------------
        # T4: Progressive Escalation to Raw L1 / `messages_archive` (Deepest Layer!)
        #     ONLY when explicit chat cue / verbatim / recent L1 request OR T1+T2+T3 found NOTHING!
        # ------------------------------------------------------------------
        chat_messages: list[dict[str, Any]] = []
        recent_l1: list[dict[str, Any]] = []
        upper_has_answer = bool(kg_match.relations or eff_allowed or domain_context or historical_l2 or agenda_items)
        want_archive_gate = needs_chat_archive_lookup(
            q,
            route=pre_decision.target,
            past_l2_triggered=past_l2_dec.triggered,
            probabilities=pre_decision.probabilities,
        )
        need_t4_archive = bool(allowed_scopes) and (
            explicit_chat
            or explicit_verbatim
            or (want_archive_gate and not upper_has_answer)
        )
        need_t4_l1 = bool(allowed_scopes) and (
            wants_recent_l1
            or explicit_verbatim
            or (explicit_past_lex and not historical_l2 and not chat_messages)
        )

        if (need_t4_archive or need_t4_l1) and self.pg is not None:
            t_ar0 = time.perf_counter()
            max_tier = "T4_ARCHIVE"
            stopped_early = False
            stop_reason = "explicit_chat_or_verbatim" if (explicit_chat or explicit_verbatim or wants_recent_l1) else "escalated_no_upper_hits"

            if need_t4_archive:
                # L2-guided indexed drill-down first if we escalated through specific L2 sessions (and not a broader chat search)
                hit_l2_ids = [str(h["session_id"]) for h in historical_l2 if h.get("session_id")]
                if not hit_l2_ids and kg_match.l2_ids:
                    hit_l2_ids = list(kg_match.l2_ids)
                if hit_l2_ids and explicit_verbatim and not explicit_chat and hasattr(self.pg, "fetch_messages_by_l2_sessions"):
                    try:
                        chat_messages = self.pg.fetch_messages_by_l2_sessions(
                            hit_l2_ids, allowed_scopes=allowed_scopes, limit=4
                        )
                    except Exception:
                        chat_messages = []
                if not chat_messages and hasattr(self.pg, "search_messages_archive"):
                    try:
                        try:
                            chat_messages = self.pg.search_messages_archive(
                                q,
                                limit=4,
                                allowed_scopes=allowed_scopes,
                                sender_person_ids=mentioned_person_ids or None,
                            )
                        except TypeError:
                            chat_messages = self.pg.search_messages_archive(q, limit=4, allowed_scopes=allowed_scopes)
                    except Exception as exc:
                        log.debug("FastMemoryRetriever archive search failed: %s", exc)
                if explicit_chat and not message_digests and hasattr(self.pg, "recent_message_digests"):
                    try:
                        message_digests = self.pg.recent_message_digests(limit=5, days=14, allowed_scopes=allowed_scopes)
                    except Exception:
                        message_digests = []

            if need_t4_l1:
                try:
                    if wants_recent_l1 and hasattr(self.pg, "fetch_recent_uncompressed_l1"):
                        recent_l1 = self.pg.fetch_recent_uncompressed_l1(minutes=120, limit=8, allowed_scopes=allowed_scopes)
                    elif hasattr(self.pg, "search_memory_l1"):
                        recent_l1 = self.pg.search_memory_l1(
                            q,
                            days=14,
                            limit=6,
                            allowed_scopes=allowed_scopes,
                            speakers=mentioned_person_ids or None,
                        )
                except Exception as exc:
                    log.debug("FastMemoryRetriever L1 search failed: %s", exc)

            timings["archive_ms"] = round((time.perf_counter() - t_ar0) * 1000, 2)

        timings["context_fetch_ms"] = round((time.perf_counter() - t_ctx0) * 1000, 2)

        return RetrievalBundle(
            pre_decision=pre_decision,
            query_embedding=q_emb,
            allowed_scopes=allowed_scopes,
            kg_entities=kg_match.entities,
            kg_relations=kg_match.relations,
            kg_linked_l3_ids=kg_match.l3_ids,
            kg_linked_l2_ids=kg_match.l2_ids,
            raw_l3=raw_l3,
            eff_allowed_l3=eff_allowed,
            public_allowed_l3=public_allowed,
            l3_withheld=l3_withheld,
            vault_used=vault_used,
            vault_withheld=vault_withheld,
            agenda_items=agenda_items,
            daily_agenda_query=is_agenda,
            household_roster=household_roster,
            active_l2_session_id=active_l2_sid,
            l2_summary=l2_summary,
            past_l2_decision=past_l2_dec,
            historical_l2=historical_l2,
            chat_messages=chat_messages,
            message_digests=message_digests,
            recent_l1=recent_l1,
            domain_context=domain_context,
            max_tier_reached=max_tier,
            stopped_early=stopped_early,
            stop_reason=stop_reason,
            cache_hits=cache_hits,
            timings_ms=timings,
        )
