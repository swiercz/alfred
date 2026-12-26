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

from .connectors import SignalConnector
from .embeddings import Embedder, HashingPolishEmbedder
from .persons import PersonRegistry
from .privacy import HouseMode, PrivacyState, allowed_scopes_for_turn
from .router import needs_past_l2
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
        q_emb = self.embedder.embed_query(question) if self.embedder is not None else None
        max_dist = 0.23 if type(self.embedder).__name__ == "OnnxE5Embedder" else None
        l3_candidates = (
            self.pg.search_memory_l3(
                question,
                limit=6,
                include_unconfirmed=True,
                query_embedding=q_emb,
                max_vector_distance=max_dist,
            )
            if self.pg is not None
            else []
        )
        l2_summary = self.l2_provider(zone) if self.l2_provider is not None else ""
        active_l2_sid = self.active_l2_session_provider(zone) if self.active_l2_session_provider is not None else None
        historical_l2: list[dict[str, Any]] = []
        chat_messages: list[dict[str, Any]] = []
        message_digests: list[dict[str, Any]] = []
        allowed_scopes = allowed_scopes_for_turn(privacy, channel="public", requester_id=speaker)
        if allowed_scopes and self.pg is not None:
            past_dec = needs_past_l2(question, query_embedding=q_emb)
            if past_dec.triggered and hasattr(self.pg, "search_memory_l2"):
                try:
                    max_l2_dist = 0.25 if type(self.embedder).__name__ == "OnnxE5Embedder" else None
                    historical_l2 = self.pg.search_memory_l2(
                        question,
                        limit=4,
                        days=365,
                        query_embedding=q_emb,
                        max_vector_distance=max_l2_dist,
                        exclude_session_ids=(active_l2_sid,) if active_l2_sid else (),
                        allowed_scopes=allowed_scopes,
                    )
                except Exception:
                    historical_l2 = []
            try:
                chat_messages = self.pg.search_messages_archive(question, limit=6, allowed_scopes=allowed_scopes)
            except Exception:
                chat_messages = []
            if any(k in question.lower() for k in ("wiadomoś", "whatsapp", "messenger", "signal", "pisał", "kurier", "grupy", "przedszkol")):
                try:
                    message_digests = self.pg.recent_message_digests(limit=5, days=14, allowed_scopes=allowed_scopes)
                except Exception:
                    message_digests = []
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

        # Deliver optional `---SIGNAL---` details asynchronously to the requester's private channel
        if result.signal_details and self.signal_connector is not None:
            recipient = notify_service or speaker
            try:
                self.signal_connector.send_message(recipient, result.signal_details)
                self.stats["signal_sent"] += 1
            except Exception as exc:
                log.warning("Failed to send Signal details to %s: %s", recipient, exc)

        self.stats["turns_handled"] += 1
        return result
