"""Orchestrator CLI & Redis Streams L1->L2->L3 background worker.

Usage:
  python3 -m orchestrator.worker --chat          interactive test turn loop (Bocian/Gemma/Gemini + Postgres)
  python3 -m orchestrator.worker --l1-worker     consume Redis Stream `stream:l1_transcripts` -> Postgres + Gemma L2/L3
"""

from __future__ import annotations

import argparse
import sys
import time

from .apartment import build_default_safety_policy
from .dreaming import DreamingJob
from .egress import EgressGuard
from .embeddings import create_default_embedder
from .ha_client import DEFAULT_HA_TOOLS_SCHEMA
from .llm_client import LocalLLMClient
from .memory_pipeline import MemoryPipeline
from .privacy import PresentPerson, resolve_privacy_state
from .storage import PostgresStore, RedisL1Buffer, RedisL1Stream
from .streaming import GeminiClient
from .turn_handler import TurnHandler


def run_l1_worker() -> int:
    pg = PostgresStore()
    cache = RedisL1Buffer()
    stream = RedisL1Stream()
    pipe = MemoryPipeline(llm=LocalLLMClient(), pg=pg, l1_cache=cache, embedder=create_default_embedder())
    default_privacy = resolve_privacy_state([PresentPerson("przemek", "owner"), PresentPerson("marta", "owner")])
    print("Alfred L1->L2->L3 worker listening on Redis Stream `stream:l1_transcripts`...", flush=True)
    while True:
        batch = stream.read_batch(count=10, block_ms=2000)
        if not batch:
            continue
        by_zone: dict[str, list[dict[str, str]]] = {}
        entry_ids: list[str] = []
        for eid, fields in batch:
            entry_ids.append(eid)
            item = {"speaker": fields["speaker"], "text": fields["text"]}
            if fields.get("utterance_id"):
                item["external_utterance_id"] = str(fields["utterance_id"])
            by_zone.setdefault(fields["zone"], []).append(item)
        for zone, utterances in by_zone.items():
            res = pipe.process_chunk(zone=zone, utterances=utterances, privacy=default_privacy)
            print(
                f"[{time.strftime('%H:%M:%S')}] zone={zone} topic_changed={res['topic_changed']} "
                f"l3_candidates={len(res['l3_candidates'])}",
                flush=True,
            )
        stream.ack(*entry_ids)


def run_interactive_chat(speaker: str = "przemek") -> int:
    pg = PostgresStore()
    emb = create_default_embedder()
    llm = LocalLLMClient()
    egress = EgressGuard(log_sink=pg.log_egress)
    gemini = GeminiClient(egress=egress)
    handler = TurnHandler(
        local_llm=llm,
        safety=build_default_safety_policy(),
        gemini=gemini,
        pg=pg,
    )
    privacy = resolve_privacy_state([PresentPerson(speaker, "owner")])
    print(f"Alfred interactive test ({speaker}, mode={privacy.mode.value}). Ctrl+C / empty line to exit.")
    while True:
        try:
            q = input("\nTy> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not q:
            return 0
        facts = pg.search_memory_l3(q, limit=5, include_unconfirmed=True, query_embedding=emb.embed_query(q))
        print("Alfred> ", end="", flush=True)
        res = handler.handle_turn(
            question=q,
            requester_id=speaker,
            speaker_name=speaker.capitalize(),
            zone="salon",
            channel="public",
            privacy=privacy,
            l3_candidates=facts,
            on_sentence=lambda s: print(s, end=" ", flush=True),
        )
        print(f"\n   [route={res.route.value} backend={res.backend} facts={len(facts)}]")


def main() -> int:
    ap = argparse.ArgumentParser(description="Alfred orchestrator worker and interactive test CLI.")
    ap.add_argument("--l1-worker", action="store_true", help="run Redis Streams L1->L2->L3 consumer loop")
    ap.add_argument("--chat", action="store_true", help="run interactive TurnHandler chat loop")
    ap.add_argument("--hourly", action="store_true", help="run hourly daytime Gemma L2->L3 consolidation + pgvector indexing")
    ap.add_argument("--nightly", action="store_true", help="run nightly Gemma dreaming + classifier training")
    ap.add_argument("--weekly", action="store_true", help="run weekly 90-day deep dreaming (Qwen3.8-Flash-Next / Gemma fallback)")
    ap.add_argument("--manual-dreaming", action="store_true", help="run parameterized manual dreaming from DREAMING_* env vars (used by Qwen swap)")
    ap.add_argument("--warmup-bocian", action="store_true", help="warm Bocian KV cache for house-control (with HA tools) + local-voice")
    ap.add_argument("--speaker", default="przemek", help="speaker_id for --chat (default: przemek)")
    args = ap.parse_args()
    if args.l1_worker:
        return run_l1_worker()
    if args.chat:
        return run_interactive_chat(speaker=args.speaker)
    if args.warmup_bocian:
        print(LocalLLMClient().warmup_bocian_kv_cache(tools_schema=DEFAULT_HA_TOOLS_SCHEMA))
        return 0
    if args.manual_dreaming:
        import json  # noqa: PLC0415
        import os  # noqa: PLC0415

        action = (os.environ.get("DREAMING_ACTION") or "weekly").strip().lower()
        engine = (os.environ.get("DREAMING_ENGINE") or "qwen-flash").strip().lower()
        date_from = (os.environ.get("DREAMING_DATE_FROM") or "").strip() or None
        date_to = (os.environ.get("DREAMING_DATE_TO") or "").strip() or None
        all_time = (os.environ.get("DREAMING_ALL_TIME") or "").strip().lower() in ("1", "true", "yes")
        raw_days = (os.environ.get("DREAMING_LOOKBACK_DAYS") or "").strip()
        lookback_days = int(raw_days) if raw_days else (0 if all_time else (90 if action == "weekly" else 7))
        only_pending = (os.environ.get("DREAMING_ONLY_PENDING") or "").strip().lower() in ("1", "true", "yes")
        force = (os.environ.get("DREAMING_FORCE") or "").strip().lower() in ("1", "true", "yes")
        include_chats = (os.environ.get("DREAMING_INCLUDE_CHATS") or "1").strip().lower() not in ("0", "false", "no")
        max_batches = max(1, min(int(os.environ.get("DREAMING_MAX_BATCHES") or "16"), 500))
        zone = (os.environ.get("DREAMING_ZONE") or "").strip() or None

        pg = PostgresStore()
        egress = EgressGuard(log_sink=pg.log_egress)
        gemini = GeminiClient(egress=egress)
        dj = DreamingJob(
            llm=LocalLLMClient(),
            pg=pg,
            embedder=create_default_embedder(),
            gemini=gemini,
            model_engine=engine,
        )
        if action == "l1_to_l2":
            res = dj.compress_l1_to_l2(
                max_batches=max_batches,
                zone=zone,
                include_chats=include_chats,
                max_chat_batches=max_batches,
                date_from=date_from,
                date_to=date_to,
                lookback_days=lookback_days,
                all_time=all_time,
                model_engine=engine,
                record_job=True,
            )
        elif action == "l2_to_l3":
            max_l2 = 1200 if (all_time or lookback_days >= 180 or date_from) else 300
            res = dj.run_consolidation(
                kind="manual",
                lookback_days=lookback_days,
                date_from=date_from,
                date_to=date_to,
                all_time=all_time,
                strict_date_window=True,
                model_engine=engine,
                only_pending=not force,
                max_l2=max_l2,
            )
        elif action == "full":
            l1_res = dj.compress_l1_to_l2(
                max_batches=max_batches,
                zone=zone,
                include_chats=include_chats,
                max_chat_batches=max_batches,
                date_from=date_from,
                date_to=date_to,
                lookback_days=lookback_days,
                all_time=all_time,
                model_engine=engine,
                record_job=True,
            )
            max_l2 = 1200 if (all_time or lookback_days >= 180 or date_from) else 300
            l2_res = dj.run_consolidation(
                kind="manual",
                lookback_days=lookback_days,
                date_from=date_from,
                date_to=date_to,
                all_time=all_time,
                strict_date_window=True,
                model_engine=engine,
                only_pending=not force,
                max_l2=max_l2,
            )
            res = {"stage": "full", "engine": engine, "l1_to_l2": l1_res, "l2_to_l3": l2_res}
        else:
            res = dj.run_weekly_deep(
                lookback_days=lookback_days,
                date_from=date_from,
                date_to=date_to,
                all_time=all_time,
                model_engine=engine,
                only_pending=only_pending,
            )
        print("DREAMING_RESULT_JSON:" + json.dumps(res, ensure_ascii=False, default=str), flush=True)
        return 0
    if args.hourly or args.nightly or args.weekly:
        import os  # noqa: PLC0415

        from .job_tracker import (  # noqa: PLC0415
            get_schedule_lock_owner,
            refresh_schedule_lock,
            schedule_single_flight,
        )
        from .storage import RedisTtsBus  # noqa: PLC0415

        r_cli = None
        try:
            r_cli = RedisTtsBus(
                host=os.environ.get("ALFRED_REDIS_HOST", "redis"),
                port=int(os.environ.get("ALFRED_REDIS_PORT", "6379")),
            )._r
        except Exception:
            r_cli = None

        jtype = "hourly_l3" if args.hourly else ("nightly" if args.nightly else "weekly")
        ttl = 3600 if args.hourly else (7200 if args.nightly else 14400)
        owner = f"worker:{jtype}:{time.time_ns()}"
        with schedule_single_flight(r_cli, jtype, owner, ttl_s=ttl) as acquired:
            if not acquired:
                cur_own = get_schedule_lock_owner(r_cli, jtype) or "other"
                print(f"[worker] Skipping {jtype}: previous run still active (owner={cur_own})", flush=True)
                return 0
            dj = DreamingJob(llm=LocalLLMClient(), pg=PostgresStore(), embedder=create_default_embedder())
            prog_cb = lambda _p: refresh_schedule_lock(r_cli, jtype, owner, ttl_s=ttl)
            if args.hourly:
                print(dj.run_hourly_l3(lookback_hours=1, progress_cb=prog_cb))
            elif args.nightly:
                print(dj.run_nightly(progress_cb=prog_cb))
            else:
                print(dj.run_weekly_deep(lookback_days=90, progress_cb=prog_cb))
        return 0
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
