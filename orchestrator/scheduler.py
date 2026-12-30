"""24/7 Alfred Orchestrator daemon: runs L1MemoryWorker, VoiceWorker, HPS presence bridge,
and built-in cron scheduler (nightly dreaming 03:00, weekly 90-day dreaming Sun 03:30).

Usage:
  PYTHONDONTWRITEBYTECODE=1 python3 -m orchestrator.scheduler
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from audio.chimes import FillerBank
from audio.tts import MockTTSBackend, StreamingTTSSynthesizer, create_tts_backend, default_tts_config

from .apartment import build_default_safety_policy
from .classifier import AdaptiveQueryClassifier
from .connectors import CalendarConnector, SignalConnector
from .dreaming import DreamingJob
from .egress import EgressGuard
from .embeddings import create_default_embedder
from .fast_retrieval import FastMemoryRetriever
from .ha_client import DEFAULT_HA_TOOLS_SCHEMA, HomeAssistantClient
from .hps_bridge import HpsPresenceBridge
from .job_tracker import BackgroundJobTracker
from .llm_client import LocalLLMClient
from .memory_cache import HotMemoryCache
from .memory_pipeline import MemoryPipeline
from .message_bridges import (
    BridgeHealthMonitor,
    MatrixReadOnlyClient,
    MatrixReadOnlyIngestor,
    build_local_voice_note_stt,
    parse_matrix_sync_accounts,
    parse_resident_phones,
)
from .proactive import NotificationBroker, ProactiveMonitor, TravelTimeEstimator
from .priority_guard import get_priority_guard
from .router import RouteTarget, get_default_classifier, get_default_past_l2_detector
from .sentiment import SentimentEngine
from .signal_worker import SignalChatWorker
from .storage import PostgresStore, RedisL1Buffer, RedisL1Stream, RedisPrivacyStore, RedisTtsBus
from .streaming import GeminiClient, GeminiModelRouter
from .turn_handler import TurnHandler
from .voice_worker import VoiceWorker

log = logging.getLogger("alfred.scheduler")


@dataclass
class CronSchedule:
    """Simple, deterministic local-time scheduler for hourly L3, nightly, and weekly jobs."""

    hourly_minute: int = 5    # XX:05 every hour (skipped at nightly/weekly 03:xx hour)
    nightly_hour: int = 3
    nightly_minute: int = 0
    weekly_weekday: int = 6   # Sunday (Monday=0 .. Sunday=6)
    weekly_hour: int = 3
    weekly_minute: int = 30
    weekly_enabled: bool = True
    _last_run: dict[str, str] = field(default_factory=dict)

    def due_jobs(self, now: dt.datetime) -> list[str]:
        day_key = now.strftime("%Y-%m-%d")
        hour_key = now.strftime("%Y-%m-%d-%H")
        due: list[str] = []
        # Use a 15-minute window guarded by _last_run so long-running jobs never miss a cron minute boundary!
        if self.hourly_minute <= now.minute <= self.hourly_minute + 15 and now.hour != self.nightly_hour:
            if self._last_run.get("hourly_l3") != hour_key:
                self._last_run["hourly_l3"] = hour_key
                due.append("hourly_l3")
        if now.hour == self.nightly_hour and self.nightly_minute <= now.minute <= self.nightly_minute + 15:
            if self._last_run.get("nightly") != day_key:
                self._last_run["nightly"] = day_key
                due.append("nightly")
        if (
            self.weekly_enabled
            and now.weekday() == self.weekly_weekday
            and now.hour == self.weekly_hour
            and self.weekly_minute <= now.minute <= self.weekly_minute + 15
        ):
            if self._last_run.get("weekly") != day_key:
                self._last_run["weekly"] = day_key
                due.append("weekly")
        return due


def build_default_tts() -> StreamingTTSSynthesizer:
    cfg = default_tts_config()
    backend = create_tts_backend(
        engine=cfg["engine"],
        voice=cfg["voice"],
        speed=cfg["speed"],
        supertonic_steps=cfg["supertonic_steps"],
        num_threads=4,
        allow_fallback=True,
    )
    log.info(
        "Initialized global local TTS backend: %s (%d Hz, speed=%.2fx, requested=%s/%s)",
        backend.model_name,
        backend.sample_rate,
        cfg["speed"],
        cfg["engine"],
        cfg["voice"],
    )
    return StreamingTTSSynthesizer(backend)


def _load_env_file_overrides() -> None:
    """Reload mutable integration vars from mounted .env file so Admin UI restarts apply changes."""
    env_file = os.environ.get("ALFRED_ENV_FILE", "").strip()
    if not env_file or not os.path.isfile(env_file):
        return
    mutable = {
        "GEMINI_API_KEY", "GEMINI_MODEL", "GEMINI_FALLBACK_MODEL",
        "GEMINI_VOICE_MODELS", "GEMINI_RESEARCH_MODELS", "GEMINI_DEEP_MODELS",
        "GEMINI_THINKING_LEVEL", "GEMINI_ENABLE_SEARCH",
        "HA_URL", "HA_TOKEN", "SIGNAL_API_URL", "SIGNAL_SENDER_NUMBER",
        "ALFRED_CALENDAR_ICS_URLS", "MATRIX_RO_URL", "MATRIX_SYNC_ACCOUNTS",
        "ALFRED_TTS_ENGINE", "ALFRED_TTS_VOICE", "ALFRED_TTS_SPEED", "ALFRED_SUPERTONIC_STEPS",
        "ALFRED_PIPER_VOICE", "ALFRED_RESIDENT_PHONES", "ALFRED_HOUSEHOLD_CHAT_KEYWORDS",
        "ALFRED_STT_BACKEND", "ALFRED_STT_FAST_MODEL", "ALFRED_STT_ACCURATE_MODEL",
        "ALFRED_STT_GUARD_MODE", "ALFRED_STT_REFINE_MODE",
        "ALFRED_PROACTIVE_ENABLED", "ALFRED_QUIET_HOURS", "ALFRED_HOME_LOCATION",
        "ALFRED_KNOWN_PLACES_TRAVEL", "ALFRED_DEFAULT_TRAVEL_MINUTES",
        "ALFRED_DEPARTURE_BUFFER_MINUTES", "ALFRED_TRAVEL_PROVIDER", "ALFRED_OSRM_URL",
        "ALFRED_HA_HOUSE_MODE_ENTITY",
        "ALFRED_SENTIMENT_PRIMARY_MODEL", "ALFRED_SENTIMENT_FALLBACK_MODEL",
        "ALFRED_SENTIMENT_MODEL_POLICY", "ALFRED_SENTIMENT_LLM_SCOPE",
        "ALFRED_SENTIMENT_PREEMPT_CRITICAL", "ALFRED_SENTIMENT_PREEMPT_DREAMING",
        "ALFRED_SENTIMENT_PREEMPT_ACTION", "ALFRED_SENTIMENT_WEEKLY_DIGEST",
        "ALFRED_SENTIMENT_AUTO_ENABLED", "ALFRED_SENTIMENT_INTERVAL_MINUTES",
        "ALFRED_MCP_ENABLED", "ALFRED_MCP_READ_ONLY", "ALFRED_MCP_ALLOW_VAULTS",
    }
    try:
        with open(env_file, encoding="utf-8") as fh:
            for line in fh:
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                k, v = k.strip(), v.strip()
                if k in mutable:
                    os.environ[k] = v
    except Exception as exc:
        log.warning("Could not load env overrides from %s: %s", env_file, exc)


def run_daemon(
    *,
    stop_event: threading.Event | None = None,
    schedule: CronSchedule | None = None,
) -> None:
    _load_env_file_overrides()
    stop = stop_event or threading.Event()
    weekly_external = os.environ.get("ALFRED_WEEKLY_EXTERNAL", "").strip().lower() in ("1", "true", "yes")
    sched = schedule or CronSchedule(weekly_enabled=not weekly_external)

    redis_host = os.environ.get("ALFRED_REDIS_HOST", "127.0.0.1")
    redis_port = int(os.environ.get("ALFRED_REDIS_PORT", "6379"))
    redis_l1_host = os.environ.get("ALFRED_REDIS_L1_HOST", redis_host)
    redis_l1_port = int(os.environ.get("ALFRED_REDIS_L1_PORT", "6380"))

    pg = PostgresStore()
    embedder = create_default_embedder()
    egress = EgressGuard(log_sink=pg.log_egress)
    llm = LocalLLMClient()
    safety = build_default_safety_policy()
    privacy_store = RedisPrivacyStore(host=redis_host, port=redis_port)
    ha = HomeAssistantClient(safety=safety, on_house_mode=privacy_store.set_house_mode)
    hps = HpsPresenceBridge(
        on_private_change=privacy_store.set_private,
        on_presence_change=privacy_store.set_presence_snapshot,
    )
    try:
        db_persons = pg.load_persons()
        if db_persons.all():
            hps.registry = db_persons
    except Exception as exc:
        log.warning("Could not load persons directory from PostgreSQL on startup: %s", exc)
    for z in privacy_store.list_private_zones():
        hps.set_private_mode(z, True)
    saved_zones = privacy_store.get_presence_snapshot()
    if saved_zones:
        hps.apply_presence_event({"zones": saved_zones})
    redis_l1 = RedisL1Buffer(host=redis_l1_host, port=redis_l1_port)
    tts_bus = RedisTtsBus(host=redis_host, port=redis_port)
    priority_guard = get_priority_guard()
    priority_guard.attach_redis(tts_bus._r, source="orchestrator")
    gemini_router = GeminiModelRouter(redis_client=tts_bus._r)
    gemini = GeminiClient(egress=egress, router=gemini_router)
    classifier = get_default_classifier()
    try:
        for q_text, lbl, src in pg.load_router_examples():
            try:
                classifier.learn(q_text, RouteTarget(lbl), source=src or "db")
            except ValueError:
                continue
    except Exception as exc:
        log.warning("Could not load persisted router examples on startup: %s", exc)
    try:
        if classifier.attach_embedder(embedder):
            log.info("Attached %s semantic vector index to AdaptiveQueryClassifier", type(embedder).__name__)
    except Exception as exc:
        log.warning("Could not attach semantic embedder to router: %s", exc)
    try:
        if get_default_past_l2_detector().attach_embedder(embedder):
            log.info("Attached %s semantic vector index to NeedsPastL2Detector", type(embedder).__name__)
    except Exception as exc:
        log.warning("Could not attach semantic embedder to NeedsPastL2Detector: %s", exc)
    dreaming = DreamingJob(pg=pg, llm=llm, classifier=classifier, embedder=embedder)
    sentiment_engine = SentimentEngine(
        pg=pg,
        embedder=embedder,
        llm=llm,
        priority_guard=priority_guard,
        redis_client=tts_bus._r,
    )
    signal_conn = SignalConnector()
    if signal_conn.base_url:
        try:
            signal_conn.ensure_sender_number()
        except Exception as exc:
            log.debug("Signal account auto-discovery on startup skipped: %s", exc)
    calendar_conn = CalendarConnector(
        pg=pg,
        redis_client=tts_bus._r,
        embedder=embedder,
        person_registry_provider=pg.load_persons,
    )

    l1_stream = RedisL1Stream(host=redis_host, port=redis_port, stream_key="stream:l1_transcripts", group="orchestrator")
    wake_stream = RedisL1Stream(host=redis_host, port=redis_port, stream_key="stream:wake_commands", group="voice")
    try:
        pg.ensure_kg_links_schema()
        pg.rebuild_kg_links_and_scopes()
        bt_fix = pg.backfill_temporal_dates()
        if bt_fix.get("l2_updated") or bt_fix.get("l3_updated"):
            log.info("Orchestrator startup bi-temporal backfill: %s", bt_fix)
    except Exception as exc:
        log.warning("Orchestrator startup KG/temporal schema check skipped: %s", exc)
    hot_cache = HotMemoryCache(pg=pg, redis_client=tts_bus._r)
    try:
        from .product_classifier import ReceiptProductClassifier  # noqa: PLC0415
        from .purchase_categories import set_active_product_classifier  # noqa: PLC0415

        prod_clf = ReceiptProductClassifier(pg=pg, embedder=embedder, redis_client=tts_bus._r)
        set_active_product_classifier(prod_clf)
        log.info("Orchestrator startup: attached ReceiptProductClassifier (%d examples)", len(prod_clf._examples))
    except Exception as exc:
        log.debug("Orchestrator startup: ReceiptProductClassifier skipped: %s", exc)
    try:
        hot_cache.get_kg_index()
        hot_cache.get_l3_index()
        log.info("Warmed Redis/RAM hot KG + L3 memory indexes")
    except Exception as exc:
        log.debug("Orchestrator startup cache warmup skipped: %s", exc)
    retriever = FastMemoryRetriever(pg=pg, cache=hot_cache, embedder=embedder, calendar=calendar_conn)
    pipeline = MemoryPipeline(llm=llm, pg=pg, l1_cache=redis_l1, embedder=embedder, hot_cache=hot_cache)
    tts = build_default_tts()

    def _resolve_ha_house_mode() -> str:
        ent = os.environ.get("ALFRED_HA_HOUSE_MODE_ENTITY", "").strip()
        if ent and not ha.dry_run:
            try:
                st = ha.get_state(ent)
                if st and st.get("state"):
                    val = str(st["state"]).strip().lower()
                    if val in ("day", "night", "movie", "away", "holiday"):
                        return val
            except Exception:
                pass
        return privacy_store.get_house_mode()

    proactive_broker = NotificationBroker(
        pg=pg,
        signal_connector=signal_conn,
        redis_client=tts_bus._r,
        tts=tts,
        on_voice=lambda z, res: tts_bus.publish_audio(z, res.pcm16, sample_rate=res.sample_rate),
        privacy_provider=hps.privacy_state_for,
        occupied_zones_provider=hps.snapshot_zones,
        ha_house_mode_provider=_resolve_ha_house_mode,
        person_registry=hps.registry,
    )
    proactive_monitor = ProactiveMonitor(
        broker=proactive_broker,
        calendar=calendar_conn,
        travel=TravelTimeEstimator(),
        pg=pg,
    )

    matrix_ro_url = os.environ.get("MATRIX_RO_URL", "").strip()
    matrix_client = MatrixReadOnlyClient(matrix_ro_url) if matrix_ro_url else None
    matrix_accounts = parse_matrix_sync_accounts(os.environ.get("MATRIX_SYNC_ACCOUNTS", ""))
    matrix_ingestor: MatrixReadOnlyIngestor | None = None
    if matrix_client is not None and matrix_accounts:
        res_ids = pg.load_resident_bridge_identifiers(parse_resident_phones())
        matrix_ingestor = MatrixReadOnlyIngestor(
            client=matrix_client,
            accounts=matrix_accounts,
            store=pg,
            llm=llm,
            stt_factory=build_local_voice_note_stt,
            sync_token_get=lambda owner: tts_bus._r.get(f"alfred:matrix:sync_token:{owner}"),
            sync_token_set=lambda owner, tok: tts_bus._r.set(f"alfred:matrix:sync_token:{owner}", tok),
            resident_identifiers=res_ids,
            scope_override_lookup=pg.get_chat_scope_override,
            on_urgent_digest=proactive_monitor.notify_urgent_digest,
            person_registry_provider=pg.load_persons,
            lid_map_provider=pg.load_whatsapp_lid_map,
            bridge_ts_lookup=pg.lookup_bridge_message_timestamp,
            bridge_identity_lookup=pg.lookup_bridge_event_identity,
        )
    bridge_monitor = BridgeHealthMonitor(
        matrix_client=matrix_client,
        signal_api_url=signal_conn.base_url,
        store=pg,
    )

    def _on_shopping_changed() -> None:
        hot_cache.invalidate_l3()
        try:
            from .household_ledger import ShoppingListManager, SignalHouseholdBoard  # noqa: PLC0415
            from .signal_worker import load_signal_chat_config, resolve_household_signal_group  # noqa: PLC0415

            scfg = load_signal_chat_config(tts_bus._r)
            if scfg.get("sync_shopping_board_enabled", True) and not getattr(signal_conn, "dry_run", True):
                hh = resolve_household_signal_group(signal_conn, redis_client=tts_bus._r, person_registry=hps.registry)
                if hh is not None:
                    board = SignalHouseholdBoard(signal_connector=signal_conn, pg=pg, redis_client=tts_bus._r)
                    board.upsert_board_message(
                        board_key="household:shopping",
                        target_chat=hh[0],
                        text=ShoppingListManager(pg).format_signal_board(scope="HOUSEHOLD"),
                        is_group=True,
                    )
        except Exception as exc:
            log.debug("Auto Signal shopping board edit skipped: %s", exc)

    turn_handler = TurnHandler(
        local_llm=llm,
        safety=safety,
        gemini=gemini,
        pg=pg,
        calendar=calendar_conn,
        ha_tools_schema=DEFAULT_HA_TOOLS_SCHEMA,
        tool_executor=ha.as_tool_executor(device_state_provider=ha.fetch_device_state),
        on_forget=lambda zone, secs: redis_l1.forget_last(zone, seconds=secs),
        on_private_mode=hps.set_private_mode,
        on_calendar_changed=hot_cache.invalidate_agenda,
        on_shopping_changed=_on_shopping_changed,
        on_expense_changed=hot_cache.invalidate_l3,
    )

    filler_bank = FillerBank()
    try:
        n_fillers = filler_bank.preload(tts.backend)
        log.info("Preloaded %d in-RAM Polish TTS fillers for zero-silence responses", n_fillers)
    except Exception as exc:
        log.warning("Could not preload TTS fillers: %s", exc)

    voice_worker = VoiceWorker(
        wake_stream=wake_stream,
        turn_handler=turn_handler,
        tts=tts,
        pg=pg,
        embedder=embedder,
        l2_provider=pipeline.get_l2_summary,
        active_l2_session_provider=pipeline.get_active_session_id,
        privacy_provider=hps.privacy_state_for,
        person_registry=hps.registry,
        signal_connector=signal_conn,
        redis_client=tts_bus._r,
        calendar_connector=calendar_conn,
        hot_cache=hot_cache,
        retriever=retriever,
        filler_bank=filler_bank,
        on_audio=lambda z, res: tts_bus.publish_audio(z, res.pcm16, sample_rate=res.sample_rate),
    )

    # Warm Bocian's KV cache for both HA tools + plain voice prefixes so the first turn is fast
    job_tracker = BackgroundJobTracker(redis_client=tts_bus._r, source="orchestrator")
    job_tracker.clear_stale_for_source()
    try:
        from .sentiment import clear_stale_sentiment_run_lock  # noqa: PLC0415

        clear_stale_sentiment_run_lock(tts_bus._r, "orchestrator")
    except Exception:
        pass
    try:
        from .ereceipts import clear_stale_ereceipts_lock  # noqa: PLC0415

        clear_stale_ereceipts_lock(tts_bus._r, "orchestrator")
    except Exception:
        pass
    try:
        from .job_tracker import clear_stale_schedule_locks  # noqa: PLC0415

        clear_stale_schedule_locks(tts_bus._r, "orchestrator")
    except Exception:
        pass

    def _warmup_bocian_cache() -> None:
        try:
            with job_tracker.track(
                kind="bocian_warmup",
                label="Rozgrzewanie KV-cache Bociana",
                detail="Prompt systemowy + narzędzia HA",
                tab="system",
                subtab="models",
                severity="blue",
                model="Bocian-S-1.01",
                model_key="bocian",
                stage="KV-cache warmup",
            ):
                stats = llm.warmup_bocian_kv_cache(tools_schema=DEFAULT_HA_TOOLS_SCHEMA)
                log.info("Bocian KV cache warmed up (house-control + local-voice): %s", stats)
        except Exception as exc:
            log.debug("Bocian warmup skipped: %s", exc)

    threading.Thread(target=_warmup_bocian_cache, name="bocian-warmup", daemon=True).start()

    def _l1_loop() -> None:
        while not stop.is_set():
            try:
                entries = l1_stream.read_batch(consumer="orchestrator-l1", count=20, block_ms=500)
                if not entries:
                    continue
                acked: list[str] = []
                by_zone: dict[str, list[dict[str, str]]] = {}
                for eid, fields in entries:
                    if fields.get("event") == "utterance_refined":
                        acked.append(eid)
                        continue
                    zone = str(fields.get("zone") or "salon")
                    speaker = str(fields.get("speaker") or "unknown")
                    text = str(fields.get("text") or "").strip()
                    uid = str(fields.get("utterance_id") or "").strip()
                    if text:
                        item: dict[str, str] = {"speaker": speaker, "text": text}
                        if uid:
                            item["external_utterance_id"] = uid
                        z_list = by_zone.setdefault(zone, [])
                        # If multiple continuation events for the same utterance_id arrived in one batch, keep latest full text
                        replaced_idx = next(
                            (i for i, existing in enumerate(z_list) if uid and existing.get("external_utterance_id") == uid),
                            None,
                        )
                        if replaced_idx is not None:
                            z_list[replaced_idx] = item
                        else:
                            z_list.append(item)
                    acked.append(eid)
                for zone, utts in by_zone.items():
                    # persist_l1=False because standalone L1Archiver persists raw L1 to memory_l1
                    with job_tracker.track(
                        kind="l1_compress",
                        label=f"Kompresja rozmowy L1 → L2 ({zone})",
                        detail=f"Przetwarzanie {len(utts)} wypowiedzi…",
                        tab="memory",
                        subtab="dreaming",
                        severity="blue",
                        model="Gemma-4-12B",
                        model_key="gemma",
                        done=0,
                        total=len(utts),
                        unit="wypow.",
                        stage=f"L1→L2 ({zone})",
                        record_recent=False,
                    ):
                        pipeline.process_chunk(
                            zone=zone,
                            utterances=utts,
                            privacy=hps.privacy_state_for(zone),
                            persist_l1=False,
                        )
                if acked:
                    l1_stream.ack(*acked)
            except Exception as exc:
                log.error("L1 loop error: %s", exc)
                stop.wait(1.0)

    def _voice_loop() -> None:
        while not stop.is_set():
            try:
                voice_worker.process_batch(count=5, block_ms=500)
            except Exception as exc:
                log.error("Voice loop error: %s", exc)
                stop.wait(1.0)

    def _run_cron_job_single_flight(job: str, lock_owner: str, lock_ttl: int) -> None:
        from .job_tracker import (  # noqa: PLC0415
            JobCancelledError,
            refresh_schedule_lock,
            release_schedule_lock,
        )

        try:
            if job == "hourly_l3":
                log.info("Running scheduled hourly L3 extraction on Gemma...")
                with job_tracker.track(
                    kind="sched_hourly_l3",
                    label="Harmonogram: L2 → L3 + KG (Gemma)",
                    detail="Cogodzinna konsolidacja wiedzy",
                    tab="memory",
                    subtab="dreaming",
                    severity="warn",
                    model="Gemma-4-12B",
                    model_key="gemma",
                    stage="Cogodzinne L1→L2→L3",
                ) as jh:
                    def _on_h_prog(p: dict, _jh=jh) -> None:
                        refresh_schedule_lock(tts_bus._r, job, lock_owner, ttl_s=lock_ttl)
                        _jh.update(
                            detail=p.get("detail"),
                            done=p.get("done"),
                            total=p.get("total"),
                            unit=p.get("unit"),
                            stage=p.get("stage"),
                        )

                    r_h = dreaming.run_hourly_l3(lookback_hours=1, progress_cb=_on_h_prog)
                    jh.finish_done = int(r_h.get("l2_processed") or 0)
                    jh.finish_total = int(r_h.get("l2_count") or jh.finish_done or 0) or None
                    jh.finish_unit = "L2"
                    jh.finish_detail = f"L2: {r_h.get('l2_processed', 0)} • nowe fakty: {r_h.get('new_facts', 0)}, encje: {r_h.get('entities', 0)}"
                    log.info("Hourly L3 done: %s", r_h)
            elif job == "nightly":
                log.info("Running scheduled nightly dreaming...")
                with job_tracker.track(
                    kind="sched_nightly",
                    label="Harmonogram: Nocny Dreaming (03:00)",
                    detail="Gemma-4-12B • L1→L2→L3 + KG",
                    tab="memory",
                    subtab="dreaming",
                    severity="warn",
                    model="Gemma-4-12B",
                    model_key="gemma",
                    stage="Nocny Dreaming",
                ) as jh:
                    def _on_n_prog(p: dict, _jh=jh) -> None:
                        refresh_schedule_lock(tts_bus._r, job, lock_owner, ttl_s=lock_ttl)
                        _jh.update(
                            detail=p.get("detail"),
                            done=p.get("done"),
                            total=p.get("total"),
                            unit=p.get("unit"),
                            stage=p.get("stage"),
                        )

                    r_n = dreaming.run_nightly(progress_cb=_on_n_prog)
                    jh.finish_done = int(r_n.get("l2_processed") or 0)
                    jh.finish_total = int(r_n.get("l2_count") or jh.finish_done or 0) or None
                    jh.finish_unit = "L2"
                    jh.finish_detail = f"L2: {r_n.get('l2_processed', 0)} • fakty: {r_n.get('new_facts', 0)}, router: {r_n.get('router_labeled', 0)}"
                    log.info("Nightly dreaming done: %s", r_n)
            elif job == "weekly":
                swap_cmd = os.environ.get("ALFRED_WEEKLY_SWAP_CMD", "").strip()
                with job_tracker.track(
                    kind="sched_weekly",
                    label="Harmonogram: Weekly Dreaming (90 dni)",
                    detail="Głęboka konsolidacja 90 dni (Qwen / Gemma)",
                    tab="memory",
                    subtab="dreaming",
                    severity="warn",
                    model="Qwen3.8-Flash" if swap_cmd else "Gemma-4-12B",
                    model_key="qwen-flash" if swap_cmd else "gemma",
                    stage="Weekly 90d",
                    ttl_s=3600,
                ) as jh:
                    def _on_w_prog(p: dict, _jh=jh) -> None:
                        refresh_schedule_lock(tts_bus._r, job, lock_owner, ttl_s=lock_ttl)
                        _jh.update(
                            detail=p.get("detail"),
                            done=p.get("done"),
                            total=p.get("total"),
                            unit=p.get("unit"),
                            stage=p.get("stage"),
                        )

                    if swap_cmd:
                        log.info("Running weekly 90-day dreaming via swap hook: %s", swap_cmd)
                        proc = subprocess.Popen(swap_cmd, shell=True)
                        last_ref = time.monotonic()
                        while proc.poll() is None:
                            if jh.is_cancelled() or stop.is_set():
                                try:
                                    proc.terminate()
                                    proc.wait(timeout=5)
                                except Exception:
                                    try:
                                        proc.kill()
                                    except Exception:
                                        pass
                                raise JobCancelledError(jh.job_id, "Zatrzymano ręcznie Weekly Swap")
                            if (time.monotonic() - last_ref) >= 60.0:
                                refresh_schedule_lock(tts_bus._r, job, lock_owner, ttl_s=lock_ttl)
                                last_ref = time.monotonic()
                            stop.wait(0.5)
                        if proc.returncode != 0:
                            log.warning("Weekly swap hook exited %d -> falling back to Gemma", proc.returncode)
                            jh.update("Fallback na Gemma-4-12B…", model="Gemma-4-12B", model_key="gemma")
                            r_w = dreaming.run_weekly_deep(progress_cb=_on_w_prog)
                            jh.finish_done = int(r_w.get("l2_processed") or 0)
                            jh.finish_unit = "L2"
                            log.info("Weekly fallback dreaming done: %s", r_w)
                    else:
                        log.info("Running scheduled weekly 90-day dreaming...")
                        r_w = dreaming.run_weekly_deep(progress_cb=_on_w_prog)
                        jh.finish_done = int(r_w.get("l2_processed") or 0)
                        jh.finish_total = int(r_w.get("l2_count") or jh.finish_done or 0) or None
                        jh.finish_unit = "L2"
                        jh.finish_detail = f"Weekly L2: {r_w.get('l2_processed', 0)} • fakty: {r_w.get('new_facts', 0)}"
                        log.info("Weekly dreaming done: %s", r_w)
        except Exception as exc:
            if isinstance(exc, JobCancelledError):
                log.info("Scheduled job %s cancelled by user: %s", job, exc)
            else:
                log.error("Scheduled job %s failed: %s", job, exc)
        finally:
            release_schedule_lock(tts_bus._r, job, lock_owner)

    def _cron_loop() -> None:
        from .job_tracker import get_schedule_lock_owner, try_acquire_schedule_lock  # noqa: PLC0415

        ttl_by_job = {"hourly_l3": 3600, "nightly": 7200, "weekly": 14400}
        while not stop.is_set():
            for job in sched.due_jobs(dt.datetime.now()):
                lock_ttl = ttl_by_job.get(job, 3600)
                lock_owner = f"orchestrator:{job}:{time.time_ns()}"
                if not try_acquire_schedule_lock(tts_bus._r, job, lock_owner, ttl_s=lock_ttl):
                    cur_owner = get_schedule_lock_owner(tts_bus._r, job) or "inny proces"
                    log.info(
                        "Skipping scheduled job %s — previous run still active (owner=%s)",
                        job,
                        cur_owner,
                    )
                    continue
                threading.Thread(
                    target=_run_cron_job_single_flight,
                    args=(job, lock_owner, lock_ttl),
                    name=f"cron-{job}",
                    daemon=True,
                ).start()
            stop.wait(15.0)

    def _bridges_loop() -> None:
        next_health_at = 0.0
        while not stop.is_set():
            now_mono = time.monotonic()
            if now_mono >= next_health_at:
                try:
                    status = bridge_monitor.check_all()
                    log.debug("Bridge health: %s", {k: v["status"] for k, v in status.items()})
                except Exception as exc:
                    log.warning("Bridge health check error: %s", exc)
                next_health_at = now_mono + 300.0
            if matrix_ingestor is not None:
                try:
                    n_new = matrix_ingestor.poll_once(timeout_ms=5000)
                    if n_new:
                        log.info("Archived %d new WhatsApp/Messenger message(s) (read-only)", n_new)
                except Exception as exc:
                    log.warning("Matrix read-only sync error: %s", exc)
                    stop.wait(5.0)
            else:
                stop.wait(5.0)

    def _proactive_loop() -> None:
        from .job_tracker import schedule_single_flight  # noqa: PLC0415

        while not stop.is_set():
            enabled = os.environ.get("ALFRED_PROACTIVE_ENABLED", "1").strip().lower() not in ("0", "false", "off", "no")
            if enabled:
                pro_owner = f"orchestrator:proactive_monitor:{time.time_ns()}"
                with schedule_single_flight(tts_bus._r, "proactive_monitor", pro_owner, ttl_s=300) as acquired:
                    if not acquired:
                        log.debug("Skipping scheduled proactive_monitor tick — previous run still active")
                    else:
                        try:
                            out = proactive_monitor.run_once()
                            if out.get("dispatched_count"):
                                log.info("Proactive monitor dispatched %d alert(s): %s", out["dispatched_count"], out["dispatched"])
                        except Exception as exc:
                            log.warning("Proactive monitor tick error: %s", exc)
            stop.wait(30.0)

    signal_worker = SignalChatWorker(
        signal_connector=signal_conn,
        turn_handler=turn_handler,
        retriever=retriever,
        pg=pg,
        redis_client=tts_bus._r,
        person_registry_provider=pg.load_persons,
        calendar_connector=calendar_conn,
        stt_factory=build_local_voice_note_stt,
    )

    def _signal_loop() -> None:
        if not signal_conn.base_url:
            return
        signal_worker.run_forever(stop)

    def _sentiment_loop() -> None:
        # Periodically score newly arrived L1 utterances & chat messages 100% locally.
        # Interval is live-configurable (default 15 min) and strictly single-flight (never overlaps a previous run).
        from .sentiment import (  # noqa: PLC0415
            DEFAULT_SENTIMENT_INTERVAL_MINUTES,
            record_sentiment_last_run,
            refresh_sentiment_run_lock,
            release_sentiment_run_lock,
            try_acquire_sentiment_run_lock,
        )

        stop.wait(15.0)
        last_tick_mono: float | None = None
        while not stop.is_set():
            scfg = sentiment_engine.active_model_config() if hasattr(sentiment_engine, "active_model_config") else {}
            auto_en = bool(scfg.get("auto_enabled", True))
            iv_min = max(1, int(scfg.get("auto_interval_minutes") or DEFAULT_SENTIMENT_INTERVAL_MINUTES))
            iv_sec = float(iv_min * 60)

            if not auto_en:
                stop.wait(5.0)
                continue

            now_m = time.monotonic()
            if last_tick_mono is not None and (now_m - last_tick_mono) < iv_sec:
                # Sleep in short slices so UI changes to interval/enable take effect within 5s without restart
                stop.wait(min(5.0, iv_sec - (now_m - last_tick_mono)))
                continue

            lock_owner = f"orchestrator:live:{time.time_ns()}"
            if not try_acquire_sentiment_run_lock(tts_bus._r, lock_owner, ttl_s=900):
                log.debug("Skipping scheduled sentiment_live tick — previous sentiment job still running")
                stop.wait(15.0)
                continue

            try:
                # Cheap pre-check before emitting a tracked Redis job
                has_pending = True
                try:
                    with pg._tx() as cur:
                        cur.execute(
                            """
                            SELECT (
                                EXISTS(
                                    SELECT 1 FROM messages_archive m
                                    WHERE NOT EXISTS (
                                        SELECT 1 FROM sentiment_records sr
                                        WHERE sr.source_kind = 'message' AND sr.source_id = m.msg_id
                                    ) LIMIT 1
                                )
                                OR EXISTS(
                                    SELECT 1 FROM memory_l1 l1
                                    WHERE NOT EXISTS (
                                        SELECT 1 FROM sentiment_records sr
                                        WHERE sr.source_kind = 'l1' AND sr.source_id = l1.utterance_id
                                    ) LIMIT 1
                                )
                            )
                            """
                        )
                        has_pending = bool((cur.fetchone() or (False,))[0])
                except Exception:
                    has_pending = True
                if not has_pending:
                    record_sentiment_last_run(tts_bus._r, status="ok", detail="brak nowych wpisów", scored=0, threads_scored=0)
                    last_tick_mono = time.monotonic()
                    continue

                llm_scope = str(scfg.get("llm_scope") or "summary_only").strip().lower()
                s_prim = str(scfg.get("primary_model") or "gemma").strip().lower()
                if llm_scope == "summary_only" or s_prim == "e5_lexicon":
                    s_m_lbl, s_m_key = "E5-Large (CPU)", "embedder"
                elif s_prim == "bocian":
                    s_m_lbl, s_m_key = "Bocian-S-1.01", "bocian"
                elif s_prim in ("qwen", "qwen-flash"):
                    s_m_lbl, s_m_key = "Qwen3.8-Flash", "qwen-flash"
                else:
                    s_m_lbl, s_m_key = "Gemma-4-12B", "gemma"

                with job_tracker.track(
                    kind="sentiment_live",
                    label=f"Automatyczna analiza sentymentu (co {iv_min} min)",
                    detail="Sprawdzanie nowych wiadomości i L1…",
                    tab="sentiment",
                    severity="blue",
                    model=s_m_lbl,
                    model_key=s_m_key,
                    unit="wątków",
                    stage="Auto sentyment",
                    record_recent=False,
                ) as jh:
                    def _on_live_sent_prog(p: dict[str, Any], _jh=jh) -> None:
                        refresh_sentiment_run_lock(tts_bus._r, lock_owner, ttl_s=900)
                        ch_d = p.get("channels_done")
                        ch_t = p.get("channels_total")
                        sub_d = p.get("sub_done")
                        sub_t = p.get("sub_total")
                        cur_ch = str(p.get("current_channel") or "").strip()
                        th_s = int(p.get("threads_scored") or 0)
                        sc = int(p.get("scored") or 0)
                        if sub_t:
                            _jh.update(
                                f"Kanał {int(ch_d or 0) + 1}/{ch_t or '?'}{f' ({cur_ch})' if cur_ch else ''} • wątek {sub_d}/{sub_t}",
                                done=int(sub_d or 0),
                                total=int(sub_t),
                                unit="wątków",
                                stage=cur_ch or "Auto sentyment",
                            )
                        elif ch_t:
                            _jh.update(
                                f"Kanały {ch_d}/{ch_t} • oceniono {th_s} wątków ({sc} wiad.)",
                                done=int(ch_d or 0),
                                total=int(ch_t),
                                unit="kanałów",
                                stage=cur_ch or "Auto sentyment",
                            )

                    res = sentiment_engine.score_pending(
                        limit=80,
                        include_vaults=True,
                        progress_cb=_on_live_sent_prog,
                        cancel_event=jh.as_cancel_event(),
                    )
                    if res.get("preempted"):
                        jh.finish_detail = f"Ustąpiło priorytetu ({res.get('preempted_by')})"
                        record_sentiment_last_run(
                            tts_bus._r,
                            status="preempted",
                            detail=jh.finish_detail,
                            scored=int(res.get("scored") or 0),
                            threads_scored=int(res.get("threads_scored") or 0),
                        )
                        log.debug(
                            "Live sentiment tick yielded to higher priority (%s) after %d scored",
                            res.get("preempted_by"),
                            res.get("scored", 0),
                        )
                    elif res.get("scored") or res.get("threads_scored"):
                        jh.record_recent = True
                        jh.finish_done = int(res.get("scored") or 0)
                        jh.finish_unit = "wiad."
                        jh.finish_detail = f"Oceniono {res.get('threads_scored', 0)} wątków / {res.get('scored', 0)} wiad."
                        record_sentiment_last_run(
                            tts_bus._r,
                            status="ok",
                            detail=jh.finish_detail,
                            scored=int(res.get("scored") or 0),
                            threads_scored=int(res.get("threads_scored") or 0),
                        )
                        log.info(
                            "Live sentiment scored %d thread(s) / %d item(s) (L1=%d, chats=%d, ctx_adj=%d, analyzer=%s)",
                            res.get("threads_scored", 0),
                            res.get("scored", 0),
                            res.get("l1_scored", 0),
                            res.get("messages_scored", 0),
                            res.get("context_adjusted", 0),
                            res.get("analyzer"),
                        )
                    else:
                        record_sentiment_last_run(tts_bus._r, status="ok", detail="brak nowych wątków", scored=0, threads_scored=0)
            except Exception as exc:
                from .job_tracker import JobCancelledError  # noqa: PLC0415

                if isinstance(exc, JobCancelledError):
                    log.info("Live sentiment tick cancelled by user")
                    record_sentiment_last_run(tts_bus._r, status="cancelled", detail="Zatrzymano ręcznie")
                else:
                    log.debug("Live sentiment loop tick skipped: %s", exc)
                    record_sentiment_last_run(tts_bus._r, status="error", detail=str(exc)[:140])
            finally:
                release_sentiment_run_lock(tts_bus._r, lock_owner)
                # Next interval ALWAYS starts counting after this run fully finished (non-overlapping guarantee)
                last_tick_mono = time.monotonic()

    def _ereceipts_loop() -> None:
        # Periodically sync enabled Lidl Plus / Moja Biedronka e-receipt accounts (non-overlapping, per-account cadence)
        from .asset_store import get_default_asset_store  # noqa: PLC0415
        from .ereceipts import (  # noqa: PLC0415
            EReceiptSyncService,
            release_ereceipts_lock,
            try_acquire_ereceipts_lock,
        )

        stop.wait(30.0)
        ereceipt_svc = EReceiptSyncService(
            pg=pg,
            redis_client=tts_bus._r,
            asset_store=get_default_asset_store(),
            on_changed=hot_cache.invalidate_l3,
        )
        def _notify_session_expired(exp_item: dict[str, Any]) -> None:
            try:
                from .proactive import ProactiveAlert  # noqa: PLC0415

                aid = int(exp_item.get("account_id") or 0)
                lbl = str(exp_item.get("label") or f"konto #{aid}")
                prov = str(exp_item.get("provider") or "")
                recip = str(exp_item.get("owner_id") or "household")
                proactive_broker.dispatch(
                    ProactiveAlert(
                        source="system_health",
                        title=f"Sesja {lbl} wygasła",
                        spoken_text=f"Sesja konta {lbl} wygasła po stronie portalu. Odnów logowanie w Połączonych kontach.",
                        signal_text=(
                            f"🔐 Sesja konta {lbl} wygasła (limit czasu sesji po stronie portalu).\n"
                            f"Odnów jednorazowo logowanie w panelu Alfreda: Źródła i Integracje → Połączone konta."
                        ),
                        recipient=recip,
                        scope="HOUSEHOLD",
                        severity="normal",
                        desired_channel="signal",
                        dedup_key=f"ereceipt_reauth:{aid}:{dt.date.today().isoformat()}",
                        dedup_hours=24,
                        metadata={"account_id": aid, "provider": prov},
                    )
                )
            except Exception as _nexc:
                log.debug("Could not send session expiry notification: %s", _nexc)

        while not stop.is_set():
            try:
                accs = pg.list_receipt_provider_accounts(enabled_only=True, include_secrets=False)
                if not accs:
                    stop.wait(120.0)
                    continue
                now_utc = dt.datetime.now(dt.timezone.utc)
                has_due = False
                has_keepalive_due = False
                for a in accs:
                    st_a = str(a.get("status") or "")
                    prov_a = str(a.get("provider") or "").lower()
                    if st_a == "connected" and prov_a in ("myorlen", "tauron") and str(a.get("auth_mode") or "") != "imap_email":
                        cm_a = a.get("credentials_meta") if isinstance(a.get("credentials_meta"), dict) else {}
                        if cm_a.get("session_keepalive_enabled") is not False:
                            ka_iv = max(5, min(60, int(cm_a.get("keepalive_interval_minutes") or 10)))
                            ka_anchor = cm_a.get("last_keepalive_at") or a.get("last_sync_at") or a.get("updated_at")
                            if not ka_anchor:
                                has_keepalive_due = True
                            else:
                                try:
                                    kdt = dt.datetime.fromisoformat(str(ka_anchor))
                                    if kdt.tzinfo is None:
                                        kdt = kdt.replace(tzinfo=dt.timezone.utc)
                                    if (now_utc - kdt).total_seconds() >= ka_iv * 60:
                                        has_keepalive_due = True
                                except Exception:
                                    has_keepalive_due = True
                    if st_a == "needs_reauth":
                        continue
                    if not a.get("last_sync_at"):
                        has_due = True
                        continue
                    try:
                        ldt = dt.datetime.fromisoformat(str(a["last_sync_at"]))
                        if ldt.tzinfo is None:
                            ldt = ldt.replace(tzinfo=dt.timezone.utc)
                        if (now_utc - ldt).total_seconds() >= max(5, int(a.get("auto_sync_interval_minutes") or 60)) * 60:
                            has_due = True
                    except Exception:
                        has_due = True
                if has_due:
                    owner = f"orchestrator:ereceipts:{time.time_ns()}"
                    if try_acquire_ereceipts_lock(tts_bus._r, owner, ttl_s=600):
                        try:
                            with job_tracker.track(
                                kind="ereceipts_sync",
                                label="Synchronizacja połączonych kont (e-paragony i media)",
                                detail="Pobieranie nowych e-paragonów i faktur…",
                                tab="expenses",
                                subtab="ereceipts",
                                severity="blue",
                                model="E-Paragony API",
                                model_key="cpu",
                                unit="paragonów",
                                stage="E-Paragony sync",
                                record_recent=False,
                            ) as jh:
                                res = ereceipt_svc.sync_all_due(
                                    force=False,
                                    max_pages=2,
                                    days=30,
                                    progress_cb=lambda p, _jh=jh: _jh.update(
                                        detail=p.get("detail"),
                                        done=p.get("done"),
                                        total=p.get("total"),
                                        unit=p.get("unit"),
                                        stage=p.get("stage"),
                                    ),
                                )
                                for item_r in res.get("results") or []:
                                    if item_r.get("newly_expired") and item_r.get("provider") in ("myorlen", "tauron"):
                                        _notify_session_expired(item_r)
                                saved_n = int(res.get("saved_new") or 0)
                                prepaid_n = int(res.get("auto_booked_prepaid_count") or 0)
                                if saved_n > 0 or prepaid_n > 0:
                                    try:
                                        from .purchase_categories import get_active_product_classifier  # noqa: PLC0415

                                        _pclf = get_active_product_classifier()
                                        if _pclf is not None and saved_n > 0:
                                            _pclf.maybe_auto_teach_after_sync(pg, gemini)
                                    except Exception as _exc:
                                        log.debug("Scheduled e-receipts product auto-teach skipped: %s", _exc)
                                    jh.record_recent = True
                                    jh.finish_done = saved_n
                                    jh.finish_unit = "dokumentów"
                                    pre_note = f" (w tym auto-zaksięgowano {prepaid_n} opłac. do przodu prognoz)" if prepaid_n > 0 else ""
                                    jh.finish_detail = f"Zapisano {saved_n} nowych dokumentów{pre_note} (kont: {res.get('synced_accounts', 0)})"
                                    log.info("Auto e-receipts sync archived %d new doc(s) (prepaid_forecasts=%d)", saved_n, prepaid_n)
                        finally:
                            release_ereceipts_lock(tts_bus._r, owner)
                elif has_keepalive_due:
                    # Silent, lightweight keep-alive for connected utility portals (no invoice fetch, no modal noise)
                    ka_owner = f"orchestrator:ereceipts_ka:{time.time_ns()}"
                    if try_acquire_ereceipts_lock(tts_bus._r, ka_owner, ttl_s=120):
                        try:
                            ka_res = ereceipt_svc.keepalive_all_due(force=False)
                            if ka_res.get("checked_accounts"):
                                log.info(
                                    "Utility session keep-alive checked=%d alive=%d expired=%d",
                                    int(ka_res.get("checked_accounts") or 0),
                                    int(ka_res.get("alive_count") or 0),
                                    int(ka_res.get("expired_count") or 0),
                                )
                            for exp_item in ka_res.get("newly_expired") or []:
                                _notify_session_expired(exp_item)
                        finally:
                            release_ereceipts_lock(tts_bus._r, ka_owner)
            except Exception as exc:
                from .job_tracker import JobCancelledError  # noqa: PLC0415

                if isinstance(exc, JobCancelledError):
                    log.info("Auto e-receipts sync cancelled by user")
                else:
                    log.debug("E-receipts sync loop error: %s", exc)
            stop.wait(60.0)

    def _agents_loop() -> None:
        # 24/7 Event-Driven Domain Agents runner (Calendar, Pantry/Shopping, Finance, Comms, Sentiment, MemoryCurator)
        from .domain_agents import DomainAgentCoordinator  # noqa: PLC0415

        stop.wait(25.0)
        coordinator = DomainAgentCoordinator(
            pg=pg,
            redis_client=tts_bus._r,
            calendar=calendar_conn,
            sentiment_engine=sentiment_engine,
            proactive_monitor=proactive_monitor,
            proactive_broker=proactive_broker,
            job_tracker=job_tracker,
            on_shopping_changed=_on_shopping_changed,
            source="orchestrator",
        )
        try:
            coordinator.ensure_defaults()
        except Exception as exc:
            log.warning("DomainAgentCoordinator init skipped: %s", exc)
        while not stop.is_set():
            try:
                res = coordinator.tick()
                if res.get("events_dispatched") or res.get("agents_ran"):
                    log.info(
                        "Domain agents tick: events_dispatched=%d, agents_ran=%s",
                        res.get("events_dispatched", 0),
                        [a["agent"] for a in (res.get("agents_ran") or [])],
                    )
            except Exception as exc:
                log.warning("Domain agents tick error: %s", exc)
            stop.wait(60.0)

    threads = [
        threading.Thread(target=hps.listen_redis_pubsub, kwargs={"host": redis_host, "port": redis_port, "stop_event": stop}, name="hps-sub", daemon=True),
        threading.Thread(target=_l1_loop, name="l1-worker", daemon=True),
        threading.Thread(target=_voice_loop, name="voice-worker", daemon=True),
        threading.Thread(target=_cron_loop, name="cron-scheduler", daemon=True),
        threading.Thread(target=_bridges_loop, name="bridges-ro-worker", daemon=True),
        threading.Thread(target=_proactive_loop, name="proactive-monitor", daemon=True),
        threading.Thread(target=_signal_loop, name="signal-chat-worker", daemon=True),
        threading.Thread(target=_sentiment_loop, name="sentiment-worker", daemon=True),
        threading.Thread(target=_ereceipts_loop, name="ereceipts-worker", daemon=True),
        threading.Thread(target=_agents_loop, name="domain-agents-worker", daemon=True),
    ]
    for t in threads:
        t.start()
    log.info(
        "Alfred 24/7 Orchestrator daemon started (L1, Voice, Signal 1:1+Group, HPS, Cron, Proactive, Bridges RO=%d accounts)",
        len(matrix_accounts),
    )

    while not stop.is_set():
        stop.wait(0.5)
    for t in threads:
        t.join(timeout=3.0)
    log.info("Alfred Orchestrator daemon stopped.")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    run_daemon(stop_event=stop)
    sys.exit(0)


if __name__ == "__main__":
    main()
