"""Standalone L1Archiver process: drains Redis Stream `stream:l1_transcripts` into PostgreSQL `memory_l1`.

Decouples audio/STT latency completely from PostgreSQL disk I/O:
- Uses its own Redis consumer group (`group="archiver"`), independent from `group="orchestrator"`.
- Persists `utterance_draft` (idempotent INSERT via external_utterance_id) and applies
  `utterance_refined` (UPDATE text + text_refined + search_tsv) in PostgreSQL.

Usage:
  PYTHONDONTWRITEBYTECODE=1 python3 -m audio.archiver
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import time
from typing import Any

from orchestrator.storage import PostgresStore, RedisL1Stream

log = logging.getLogger("alfred.audio.archiver")


class L1Archiver:
    """Dedicated consumer-group worker archiving Redis L1 transcript events permanently to PostgreSQL."""

    def __init__(
        self,
        *,
        stream: RedisL1Stream,
        pg: PostgresStore,
        consumer: str = "l1-archiver-1",
    ) -> None:
        self.stream = stream
        self.pg = pg
        self.consumer = consumer
        self.stats = {
            "drafts_archived": 0,
            "continuations_merged": 0,
            "refinements_applied": 0,
            "errors": 0,
        }

    def process_batch(self, *, count: int = 50, block_ms: int = 1000) -> int:
        """Read one batch from Redis Stream, persist to PostgreSQL, and XACK only persisted entries."""
        entries = self.stream.read_batch(consumer=self.consumer, count=count, block_ms=block_ms)
        if not entries:
            return 0
        acked: list[str] = []
        for entry_id, fields in entries:
            try:
                self._handle_entry(fields)
                acked.append(entry_id)
            except Exception as exc:
                self.stats["errors"] += 1
                log.error("Failed to archive entry %s: %s", entry_id, exc)
        if acked:
            self.stream.ack(*acked)
        return len(acked)

    def _handle_entry(self, fields: dict[str, Any]) -> None:
        event = str(fields.get("event") or "utterance_draft")
        uid = fields.get("utterance_id") or None
        zone = str(fields.get("zone") or "salon")
        speaker = str(fields.get("speaker") or "unknown")
        text = str(fields.get("text") or "").strip()
        stt_model = fields.get("stt_model") or None
        conf_raw = fields.get("confidence")
        confidence = float(conf_raw) if conf_raw not in (None, "") else None
        priority = str(fields.get("priority") or "normal")
        node_id = fields.get("node_id") or None
        dur_raw = fields.get("duration_ms")
        duration_ms = int(dur_raw) if dur_raw not in (None, "") else None

        if not text:
            return

        if event == "utterance_refined" and uid:
            updated = self.pg.apply_l1_refinement(
                external_utterance_id=str(uid),
                text_refined=text,
                stt_model_refined=str(stt_model or "accurate"),
                confidence=confidence,
            )
            if not updated:
                # Refinement arrived before draft (or draft was lost): insert cleanly
                self.pg.save_l1_utterance(
                    zone=zone,
                    speaker=speaker,
                    text=text,
                    external_utterance_id=str(uid),
                    stt_model_fast=None,
                    confidence=confidence,
                    priority=priority,
                    node_id=node_id,
                    audio_duration_ms=duration_ms,
                )
                self.pg.apply_l1_refinement(
                    external_utterance_id=str(uid),
                    text_refined=text,
                    stt_model_refined=str(stt_model or "accurate"),
                    confidence=confidence,
                )
            self.stats["refinements_applied"] += 1
        elif event == "utterance_append" and uid:
            self.pg.save_l1_utterance(
                zone=zone,
                speaker=speaker,
                text=text,
                external_utterance_id=str(uid),
                stt_model_fast=str(stt_model) if stt_model else None,
                confidence=confidence,
                priority=priority,
                node_id=node_id,
                audio_duration_ms=duration_ms,
                replace_on_conflict=True,
            )
            self.stats["continuations_merged"] += 1
        else:
            self.pg.save_l1_utterance(
                zone=zone,
                speaker=speaker,
                text=text,
                external_utterance_id=str(uid) if uid else None,
                stt_model_fast=str(stt_model) if stt_model else None,
                confidence=confidence,
                priority=priority,
                node_id=node_id,
                audio_duration_ms=duration_ms,
            )
            self.stats["drafts_archived"] += 1


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(description="Alfred standalone L1 Redis -> PostgreSQL archiver")
    parser.add_argument("--redis-host", default="127.0.0.1")
    parser.add_argument("--redis-port", type=int, default=6379)
    parser.add_argument("--stream-key", default="stream:l1_transcripts")
    parser.add_argument("--group", default="archiver")
    parser.add_argument("--consumer", default="l1-archiver-1")
    args = parser.parse_args()

    stream = RedisL1Stream(
        host=args.redis_host,
        port=args.redis_port,
        stream_key=args.stream_key,
        group=args.group,
    )
    pg = PostgresStore()
    archiver = L1Archiver(stream=stream, pg=pg, consumer=args.consumer)

    running = True

    def _stop(_sig, _frame) -> None:
        nonlocal running
        running = False

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    log.info("L1Archiver started (stream=%s, group=%s, consumer=%s)", args.stream_key, args.group, args.consumer)
    while running:
        try:
            archiver.process_batch(count=50, block_ms=1000)
        except Exception as exc:
            archiver.stats["errors"] += 1
            log.warning("L1Archiver transient stream error (%s); retrying in 1.0s", exc)
            time.sleep(1.0)
    log.info("L1Archiver stopped. stats=%s", archiver.stats)
    sys.exit(0)


if __name__ == "__main__":
    main()
