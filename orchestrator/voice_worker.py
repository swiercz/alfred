"""VoiceWorker: consumes `stream:wake_commands` from Redis -> TurnHandler -> parallel streaming TTS.

Designed for minimal time-to-first-audio (TTFA) and zero awkward silence:
1. Parallel TTS pipeline: a dedicated per-turn worker thread synthesizes sentence #1 while
   TurnHandler continues reading LLM SSE tokens for sentence #2 simultaneously.
2. Pre-cached anti-silence fillers (`FillerBank`): if no sentence or chime arrives within
   `filler_delay_s` (default 0.75 s), plays an in-RAM Polish filler ("Już sprawdzam.") in 0 ms.
3. Instant `[CHIME_CONFIRM]` tone for simple HA actions without verbose speech.
4. Delivers `TurnResult.signal_details` (everything after `---SIGNAL---`) to SignalConnector.
5. Enforces `PersonRegistry` `voice_access` when configured (Resident-Only Wake Authorization).
"""

from __future__ import annotations

import datetime as dt
import logging
import queue
import threading
from typing import Any, Callable

_PL_WEEKDAYS = ("poniedziałek", "wtorek", "środa", "czwartek", "piątek", "sobota", "niedziela")


def _format_pl_now(now: dt.datetime | None = None) -> str:
    cur = now or dt.datetime.now()
    return f"{_PL_WEEKDAYS[cur.weekday()]} {cur.strftime('%d.%m.%Y %H:%M')}"

from audio.chimes import FillerBank, make_chime_confirm
from audio.tts import StreamingTTSSynthesizer, SynthesisResult

from .connectors import CalendarConnector, SignalConnector
from .embeddings import Embedder, HashingPolishEmbedder
from .fast_retrieval import FastMemoryRetriever
from .memory_cache import HotMemoryCache
from .persons import PersonRegistry
from .privacy import HouseMode, PrivacyState
from .proactive import is_household_or_child_topic
from .signal_worker import record_signal_outbound_echo, resolve_household_signal_group
from .storage import PostgresStore, RedisL1Stream
from .turn_handler import TurnHandler, TurnResult

log = logging.getLogger("alfred.voice_worker")


class VoiceWorker:
    """End-to-end voice turn consumer: Redis wake_commands -> TurnHandler -> parallel TTS + chimes + Signal."""

    def __init__(
        self,
        *,
        wake_stream: RedisL1Stream,
        turn_handler: TurnHandler,
        tts: StreamingTTSSynthesizer,
        pg: PostgresStore | None = None,
        embedder: Embedder | None = None,
        l2_provider: Callable[[str], str] | None = None,
        active_l2_session_provider: Callable[[str], str | None] | None = None,
        privacy_provider: Callable[[str], PrivacyState] | None = None,
        person_registry: PersonRegistry | None = None,
        signal_connector: SignalConnector | None = None,
        redis_client: Any = None,
        calendar_connector: CalendarConnector | None = None,
        hot_cache: HotMemoryCache | None = None,
        retriever: FastMemoryRetriever | None = None,
        filler_bank: FillerBank | None = None,
        filler_delay_s: float = 0.75,
        on_audio: Callable[[str, SynthesisResult], None] | None = None,
        consumer: str = "voice-worker-1",
    ) -> None:
        self.wake_stream = wake_stream
        self.turn_handler = turn_handler
        self.tts = tts
        self.pg = pg
        self.embedder: Embedder = embedder or HashingPolishEmbedder()
        self.l2_provider = l2_provider
        self.active_l2_session_provider = active_l2_session_provider
        self.privacy_provider = privacy_provider or (
            lambda _zone: PrivacyState(mode=HouseMode.FAMILY, present_ids=frozenset())
        )
        self.person_registry = person_registry
        self.signal_connector = signal_connector
        self.redis_client = redis_client
        self.calendar_connector = calendar_connector
        self.hot_cache = hot_cache or HotMemoryCache(pg=pg)
        self.retriever = retriever or FastMemoryRetriever(
            pg=pg,
            cache=self.hot_cache,
            embedder=self.embedder,
            calendar=calendar_connector,
        )
        self.filler_bank = filler_bank
        self.filler_delay_s = filler_delay_s
        self.on_audio = on_audio
        self.consumer = consumer
        self.stats = {
            "turns_handled": 0,
            "sentences_spoken": 0,
            "fillers_played": 0,
            "chimes_played": 0,
            "signal_sent": 0,
            "wake_denied": 0,
            "errors": 0,
        }

    def process_batch(self, *, count: int = 10, block_ms: int = 500) -> list[TurnResult]:
        entries = self.wake_stream.read_batch(consumer=self.consumer, count=count, block_ms=block_ms)
        if not entries:
            return []
        results: list[TurnResult] = []
        acked: list[str] = []
        for entry_id, fields in entries:
            try:
                res = self.handle_wake_event(fields)
                if res is not None:
                    results.append(res)
                acked.append(entry_id)
            except Exception as exc:
                self.stats["errors"] += 1
                log.error("VoiceWorker failed on %s: %s", entry_id, exc)
        if acked:
            self.wake_stream.ack(*acked)
        return results

    def _resolve_voice_access(self, speaker: str) -> tuple[str, str, str | None]:
        """Return `(voice_access, display_name, notify_service)` from PersonRegistry if configured."""
        if self.person_registry is None:
            return "full", speaker, None
        prof = self.person_registry.get(speaker)
        if prof is None:
            # Fail-safe Resident-Only Wake Authorization (DESIGN.md 1.1)
            return "none", speaker, None
        return prof.voice_access, prof.display_name, prof.notify_service

    def _format_presence(self, privacy: PrivacyState, zone: str, fallback_speaker: str) -> str:
        names: list[str] = []
        for pid in sorted(privacy.present_ids):
            prof = self.person_registry.get(pid) if self.person_registry is not None else None
            names.append(prof.display_name if prof is not None else pid)
        if not names:
            return f"{fallback_speaker} ({zone})"
        return f"{', '.join(names)} ({zone})"

    def handle_wake_event(self, fields: dict[str, Any]) -> TurnResult | None:
        question = str(fields.get("text") or "").strip()
        if not question:
            return None
        zone = str(fields.get("zone") or "salon")
        speaker = str(fields.get("speaker") or "unknown")
        voice_access, display_name, notify_service = self._resolve_voice_access(speaker)
        if voice_access == "none":
            self.stats["wake_denied"] += 1
            return None

        privacy = self.privacy_provider(zone)
        gem = getattr(self.turn_handler, "gemini", None)
        cloud_ok = gem is not None and bool(getattr(gem, "api_key", ""))
        bundle = self.retriever.retrieve(
            question=question,
            zone=zone,
            requester_id=speaker,
            channel="public",
            privacy=privacy,
            cloud_available=cloud_ok,
            person_registry=self.person_registry,
            calendar=self.calendar_connector,
            active_l2_provider=self.l2_provider,
            active_l2_session_provider=self.active_l2_session_provider,
        )
        q_emb = bundle.query_embedding
        l3_candidates = bundle.raw_l3
        l2_summary = bundle.l2_summary
        historical_l2 = bundle.historical_l2
        chat_messages = bundle.chat_messages
        message_digests = bundle.message_digests
        agenda_items = bundle.agenda_items
        kg_relations = bundle.kg_relations
        is_agenda = bundle.daily_agenda_query
        household_roster = bundle.household_roster
        domain_context = bundle.domain_context
        recent_l1 = bundle.recent_l1
        pre_decision = bundle.pre_decision
        strict_local_tts = bool(privacy.private_mode)

        # Parallel TTS queue: synthesis runs concurrently with LLM SSE streaming
        tts_q: queue.Queue[str | None] = queue.Queue()
        first_output = threading.Event()
        audio_lock = threading.Lock()

        def _emit_audio(res: SynthesisResult) -> None:
            with audio_lock:
                if self.on_audio is not None:
                    self.on_audio(zone, res)

        def _tts_consumer() -> None:
            while True:
                sent = tts_q.get()
                if sent is None:
                    tts_q.task_done()
                    break
                try:
                    audio = self.tts.synthesize_one(sent, strict_local=strict_local_tts)
                    if audio is not None:
                        self.stats["sentences_spoken"] += 1
                        _emit_audio(audio)
                except Exception as exc:
                    log.error("TTS synthesis failed: %s", exc)
                finally:
                    tts_q.task_done()

        tts_thread = threading.Thread(target=_tts_consumer, name="voice-tts-pipe", daemon=True)
        tts_thread.start()

        # Anti-silence filler timer: if no output arrives within `filler_delay_s`, play pre-cached filler
        filler_timer: threading.Timer | None = None
        if self.filler_bank is not None and self.filler_delay_s > 0:
            def _maybe_filler() -> None:
                if not first_output.is_set():
                    filler = self.filler_bank.next_filler()
                    if filler is not None and not first_output.is_set():
                        self.stats["fillers_played"] += 1
                        _emit_audio(filler)

            filler_timer = threading.Timer(self.filler_delay_s, _maybe_filler)
            filler_timer.daemon = True
            filler_timer.start()

        def _on_sentence(sentence: str) -> None:
            first_output.set()
            tts_q.put(sentence)

        try:
            result = self.turn_handler.handle_turn(
                question=question,
                requester_id=speaker,
                speaker_name=display_name,
                zone=zone,
                channel="public",
                privacy=privacy,
                voice_access=voice_access,
                now_label=_format_pl_now(),
                presence_label=self._format_presence(privacy, zone, display_name),
                l3_candidates=l3_candidates,
                l2_summary=l2_summary,
                historical_l2=historical_l2,
                chat_messages=chat_messages,
                message_digests=message_digests,
                agenda_items=agenda_items,
                kg_relations=kg_relations,
                daily_agenda_query=is_agenda,
                household_roster=household_roster,
                domain_context=domain_context,
                recent_l1=recent_l1,
                pre_decision=pre_decision,
                query_embedding=q_emb,
                on_sentence=_on_sentence,
            )
            if result.chime_confirm and not result.sentences:
                first_output.set()
                chime = make_chime_confirm(sample_rate=self.tts.backend.sample_rate)
                self.stats["chimes_played"] += 1
                _emit_audio(chime)
        finally:
            first_output.set()
            if filler_timer is not None:
                filler_timer.cancel()
            tts_q.put(None)
            tts_thread.join(timeout=15.0)

        # Deliver optional `---SIGNAL---` details to EXACTLY ONE Signal channel:
        # - household Signal group when non-vault FAMILY response concerns both residents or Romek,
        # - requester's 1:1 Signal chat otherwise.
        if result.signal_details and self.signal_connector is not None:
            prof = self.person_registry.get(speaker) if self.person_registry is not None else None
            direct_target = (
                (prof.primary_signal_recipient() if prof is not None else "")
                or notify_service
                or speaker
            )
            use_household_group = (
                not getattr(result, "vault_used", False)
                and privacy.mode == HouseMode.FAMILY
                and is_household_or_child_topic(
                    speaker,
                    "HOUSEHOLD",
                    topic_text=f"{question} {result.text} {result.signal_details}",
                    person_registry=self.person_registry,
                )
            )
            sig_target = direct_target
            is_group_target = False
            if use_household_group:
                grp = resolve_household_signal_group(
                    self.signal_connector,
                    redis_client=self.redis_client,
                    person_registry=self.person_registry,
                )
                if grp is not None and grp[0]:
                    sig_target = grp[0]
                    is_group_target = True
            try:
                canonical_target = (
                    self.signal_connector.resolve_send_group_id(sig_target)
                    if is_group_target and hasattr(self.signal_connector, "resolve_send_group_id")
                    else sig_target
                )
                record_signal_outbound_echo(self.redis_client, canonical_target, result.signal_details, timestamp=None)
                if is_group_target:
                    try:
                        sig_res = self.signal_connector.send_message(canonical_target, result.signal_details, is_group=True)
                    except TypeError:
                        sig_res = self.signal_connector.send_message(canonical_target, result.signal_details)
                else:
                    sig_res = self.signal_connector.send_message(canonical_target, result.signal_details)
                if isinstance(sig_res, dict) and sig_res.get("timestamp") is not None:
                    record_signal_outbound_echo(
                        self.redis_client,
                        canonical_target,
                        result.signal_details,
                        timestamp=int(sig_res["timestamp"]),
                    )
                self.stats["signal_sent"] += 1
            except Exception as exc:
                log.warning("Failed to send Signal details to %s: %s", sig_target, exc)

        self.stats["turns_handled"] += 1
        return result
