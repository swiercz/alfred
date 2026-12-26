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
from .llm_client import LocalLLMClient
from .privacy import L3Fact, PrivacyState, filter_l3_facts
from .router import RouteTarget, classify_query
from .safety import REFUSAL_TEXT, DeviceState, SafetyPolicy, SecurityViolationError
from .storage import PostgresStore
from .streaming import GeminiClient, SentenceChunker, stream_openai_sse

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
        ha_tools_schema: list[dict[str, Any]] | None = None,
        tool_executor: Callable[[str, dict[str, Any]], Any] | None = None,
        on_forget: Callable[[str, int], None] | None = None,
        on_private_mode: Callable[[str, bool], None] | None = None,
    ) -> None:
        self.local_llm = local_llm
        self.safety = safety
        self.gemini = gemini
        self.pg = pg
        self.ha_tools_schema = ha_tools_schema or []
        self.tool_executor = tool_executor
        self.on_forget = on_forget
        self.on_private_mode = on_private_mode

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

        cloud_ok = self.gemini is not None and bool(self.gemini.api_key)
        decision = classify_query(
            question,
            private_mode=privacy.private_mode,
            cloud_available=cloud_ok,
            query_embedding=query_embedding,
        )
        if decision.needs_background_label and self.pg is not None:
            # Queue uncertain queries for nightly Gemma labeling (zero daytime latency)
            self.pg.enqueue_router_sample(question, decision.target.value, decision.confidence)

        # Filter L3 facts according to channel & HouseMode (and audit vault reads)
        def _audit_vault(fact: L3Fact) -> None:
            if self.pg is not None:
                self.pg.log_vault_access(
                    owner_id=fact.owner_id,
                    record_type="fact",
                    record_id=fact.fact_id,
                    accessor=requester_id,
                    purpose="turn_context",
                    channel=channel,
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

        route = decision.target
        # Layer 0 Context Sensitivity Gate: if retrieved context has PRIVATE:*, SECRET, health/finance,
        # OR STRICT_LOCAL raw chat messages / historical L2 threads, force LOCAL_PRIVATE (Bocian)!
        if route in (RouteTarget.GEMINI_GENERAL, RouteTarget.GEMINI_WITH_CONTEXT):
            if has_sensitive_context(allowed_facts) or raw_chat_msgs or hist_l2_list:
                route = RouteTarget.LOCAL_PRIVATE
            elif allowed_facts or l2_summary or digests_list:
                route = RouteTarget.GEMINI_WITH_CONTEXT

        facts_text_local = self._format_facts(
            allowed_facts,
            l2_summary,
            private_note,
            historical_l2=hist_l2_list,
            chat_messages=raw_chat_msgs,
            message_digests=digests_list,
        )
        facts_text_cloud = self._format_facts(
            allowed_facts,
            l2_summary,
            private_note,
            historical_l2=(),
            chat_messages=(),
            message_digests=digests_list,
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
            try:
                return self._handle_gemini_stream(
                    route=route,
                    question=question,
                    speaker_name=speaker_name,
                    now_label=now_label,
                    facts_text=facts_text_cloud,
                    has_context=bool(allowed_facts or l2_summary or digests_list),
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
        resp = self.local_llm.run_skill("house-control", inputs, tools=self.ha_tools_schema)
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
                else:
                    raise SecurityViolationError(f"unknown tool {name!r}")
            except SecurityViolationError as exc:
                blocked.append(f"{name}: {exc}")
                self._log_action(requester_id, channel, name, args, str(exc), blocked=True)
                continue

            res = self.tool_executor(name, args) if self.tool_executor else {"ok": True}
            executed.append({"tool": name, "args": args, "result": res})
            self._log_action(requester_id, channel, name, args, "ok", blocked=False)

        if blocked and not executed:
            sents, _ = self._emit_text(REFUSAL_TEXT, on_sentence)
            return TurnResult(
                route=RouteTarget.LOCAL_HA,
                backend="policy_block",
                sentences=sents,
                blocked_tools=blocked,
                private_channel_note=private_note,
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
    ) -> str:
        lines: list[str] = []
        if l2_summary:
            lines.append(f"Bieżąca rozmowa: {l2_summary}")
        if historical_l2:
            lines.append("Powiązane archiwalne wątki rozmów (L2):")
            for item in historical_l2:
                day = str(item.get("updated_at") or "")[:10]
                z = sanitize_untrusted(str(item.get("zone") or "dom"))
                topic = sanitize_untrusted(str(item.get("topic") or "wątek"))
                summ = sanitize_untrusted(str(item.get("summary") or ""))
                head = f"[{day} | {z}]" if day else f"[{z}]"
                lines.append(f"- {head} {topic}: {summ}" if summ else f"- {head} {topic}")
        for f in facts:
            lines.append(f"- {f.content}")
        if message_digests:
            lines.append("Streszczenia ostatnich wiadomości z komunikatorów:")
            for d in message_digests:
                plat = sanitize_untrusted(str(d.get("platform") or "czat"))
                cname = sanitize_untrusted(str(d.get("chat_name") or ""))
                summ = sanitize_untrusted(str(d.get("summary") or ""))
                due = f" [termin: {sanitize_untrusted(str(d['deadline']))}]" if d.get("deadline") else ""
                lines.append(f"- [{plat} / {cname}] {summ}{due}")
        if chat_messages:
            lines.append('<data source="messages_archive">')
            for m in chat_messages:
                plat = sanitize_untrusted(str(m.get("platform") or "czat"))
                cname = sanitize_untrusted(str(m.get("chat_name") or ""))
                sender = sanitize_untrusted(str(m.get("sender_name") or "?"))
                sent_at = str(m.get("sent_at") or "")[:16].replace("T", " ")
                body = sanitize_untrusted(str(m.get("content") or ""))
                lines.append(f"[{sent_at} | {plat} / {cname}] {sender}: {body}")
            lines.append("</data>")
        if private_note:
            lines.append(private_note)
        return "\n".join(lines) if lines else "brak"
