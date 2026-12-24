"""VoiceWorker: consumes `stream:wake_commands` from Redis -> TurnHandler -> incremental sentence-by-sentence TTS.

Minimizes time-to-first-audio (TTFA): each sentence emitted by TurnHandler's `SentenceChunker`
is synthesized immediately (Piper local PL or ElevenLabs with automatic local Piper fallback
for STRICT_LOCAL/private turns) and delivered to `on_audio(zone, SynthesisResult)`.
"""

from __future__ import annotations

import logging
from typing import Any, Callable

from audio.tts import StreamingTTSSynthesizer, SynthesisResult

from .embeddings import Embedder, HashingPolishEmbedder
from .privacy import HouseMode, PrivacyState
from .storage import PostgresStore, RedisL1Stream
from .turn_handler import TurnHandler, TurnResult

log = logging.getLogger("alfred.voice_worker")


class VoiceWorker:
    """End-to-end voice turn consumer: Redis wake_commands -> TurnHandler -> Streaming TTS."""

    def __init__(
        self,
        *,
        wake_stream: RedisL1Stream,
        turn_handler: TurnHandler,
        tts: StreamingTTSSynthesizer,
        pg: PostgresStore | None = None,
        embedder: Embedder | None = None,
        l2_provider: Callable[[str], str] | None = None,
        privacy_provider: Callable[[str], PrivacyState] | None = None,
        on_audio: Callable[[str, SynthesisResult], None] | None = None,
        consumer: str = "voice-worker-1",
    ) -> None:
        self.wake_stream = wake_stream
        self.turn_handler = turn_handler
        self.tts = tts
        self.pg = pg
        self.embedder: Embedder = embedder or HashingPolishEmbedder()
        self.l2_provider = l2_provider
        self.privacy_provider = privacy_provider or (
            lambda _zone: PrivacyState(mode=HouseMode.FAMILY, present_ids=frozenset())
        )
        self.on_audio = on_audio
        self.consumer = consumer
        self.stats = {"turns_handled": 0, "sentences_spoken": 0, "errors": 0}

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

    def handle_wake_event(self, fields: dict[str, Any]) -> TurnResult | None:
        question = str(fields.get("text") or "").strip()
        if not question:
            return None
        zone = str(fields.get("zone") or "salon")
        speaker = str(fields.get("speaker") or "unknown")
        privacy = self.privacy_provider(zone)

        l3_candidates = (
            self.pg.search_memory_l3(
                question,
                limit=6,
                include_unconfirmed=True,
                query_embedding=self.embedder.embed_query(question),
            )
            if self.pg is not None
            else []
        )
        l2_summary = self.l2_provider(zone) if self.l2_provider is not None else ""
        strict_local_tts = bool(privacy.private_mode)

        def _speak_sentence(sentence: str) -> None:
            audio = self.tts.synthesize_one(sentence, strict_local=strict_local_tts)
            if audio is not None:
                self.stats["sentences_spoken"] += 1
                if self.on_audio is not None:
                    self.on_audio(zone, audio)

        result = self.turn_handler.handle_turn(
            question=question,
            requester_id=speaker,
            speaker_name=speaker,
            zone=zone,
            channel="public",
            privacy=privacy,
            l3_candidates=l3_candidates,
            l2_summary=l2_summary,
            on_sentence=_speak_sentence,
        )
        self.stats["turns_handled"] += 1
        return result
