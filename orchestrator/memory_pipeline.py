"""L1 -> L2 -> L3 conversation memory pipeline backed by Gemma-4-12B, Postgres, and Redis."""

from __future__ import annotations

import datetime as dt
import inspect
import json
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from .embeddings import Embedder, HashingPolishEmbedder
from .llm_client import LocalLLMClient, extract_source_speaker, resolve_l3_fact_candidate
from .privacy import PrivacyState
from .storage import PostgresStore, RedisL1Buffer, l2_embedding_text
from .temporal import coerce_utc_datetime, resolve_l3_fact_dates

MAX_SESSION_RECENT_LINES = 120


def empty_l2_state(zone: str, participants: Sequence[str] = ()) -> dict[str, Any]:
    return {
        "zone": zone,
        "participants": list(participants),
        "topic": "",
        "decisions": [],
        "tasks": [],
        "open_questions": [],
        "positions": [],
    }


def format_l1_lines(utterances: Sequence[Mapping[str, Any]]) -> str:
    return "\n".join(f"[{u['speaker']}] {u['text']}" for u in utterances)


@dataclass
class ZoneSession:
    session_id: str
    zone: str
    l2_state: dict[str, Any]
    recent_lines: list[str] = field(default_factory=list)
    recent_uids: list[str | None] = field(default_factory=list)
    started_at: dt.datetime | None = None
    last_utterance_at: dt.datetime | None = None


class MemoryPipeline:
    """Processes L1 utterances -> permanent Postgres + Redis cache -> L2 (Gemma) -> L3 candidates (Gemma)."""

    def __init__(
        self,
        *,
        llm: LocalLLMClient,
        pg: PostgresStore | None = None,
        l1_cache: RedisL1Buffer | None = None,
        embedder: Embedder | None = None,
        hot_cache: Any = None,
    ) -> None:
        self.llm = llm
        self.pg = pg
        self.l1_cache = l1_cache
        self.embedder: Embedder = embedder or HashingPolishEmbedder()
        self.hot_cache = hot_cache
        self.sessions: dict[str, ZoneSession] = {}
        self._sessions_lock = threading.RLock()

    def get_l2_summary(self, zone: str) -> str:
        """Thread-safe snapshot of the active L2 summary for `zone` (used by VoiceWorker)."""
        with self._sessions_lock:
            sess = self.sessions.get(zone)
            if sess is None or not self._has_context(sess):
                return ""
            return self._summarize_l2(sess.l2_state, sess.recent_lines)

    def get_active_session_id(self, zone: str) -> str | None:
        with self._sessions_lock:
            sess = self.sessions.get(zone)
            return sess.session_id if sess is not None else None

    def _scrub_recent_l1(self, zone: str, *, seconds: int = 60) -> None:
        if self.l1_cache is not None:
            self.l1_cache.forget_last(zone, seconds=seconds)
        if self.hot_cache is not None and hasattr(self.hot_cache, "clear_active_l2"):
            self.hot_cache.clear_active_l2(zone)
        if self.pg is not None:
            self.pg.delete_l1_recent(zone, seconds=seconds)

    def ingest_utterance(
        self,
        *,
        zone: str,
        speaker: str,
        text: str,
        privacy: PrivacyState,
        ts: float | None = None,
        persist_l1: bool = True,
        external_utterance_id: str | None = None,
    ) -> int | None:
        """Persist a single L1 utterance (or update in place on continuation) or scrub if recording is disallowed."""
        if not privacy.allow_recording:
            # REMOTE_AUDIENCE or PRIVATE_MODE: drop utterance and scrub last 60s from cache + Postgres
            self._scrub_recent_l1(zone, seconds=60)
            return None

        uid = (external_utterance_id or "").strip() or None
        utt_dt = coerce_utc_datetime(ts) or dt.datetime.now(dt.timezone.utc)
        formatted_line = f"[{speaker}] {text}"
        with self._sessions_lock:
            sess = self._ensure_session(zone, [speaker])
            if sess.started_at is None or utt_dt < sess.started_at:
                sess.started_at = utt_dt
            if sess.last_utterance_at is None or utt_dt > sess.last_utterance_at:
                sess.last_utterance_at = utt_dt
            if speaker not in sess.l2_state["participants"]:
                sess.l2_state["participants"].append(speaker)
            replaced = False
            if uid and len(sess.recent_uids) == len(sess.recent_lines):
                for idx in range(len(sess.recent_uids) - 1, -1, -1):
                    if sess.recent_uids[idx] == uid:
                        sess.recent_lines[idx] = formatted_line
                        replaced = True
                        break
            if not replaced:
                sess.recent_lines.append(formatted_line)
                sess.recent_uids.append(uid)
                if len(sess.recent_lines) > MAX_SESSION_RECENT_LINES:
                    trim = len(sess.recent_lines) - MAX_SESSION_RECENT_LINES
                    del sess.recent_lines[:trim]
                    del sess.recent_uids[:trim]
            session_id = sess.session_id

        if self.l1_cache is not None:
            try:
                self.l1_cache.append_utterance(zone, speaker, text, ts=ts, external_utterance_id=uid)
            except TypeError:
                self.l1_cache.append_utterance(zone, speaker, text, ts=ts)
        if persist_l1 and self.pg is not None:
            return self.pg.save_l1_utterance(
                zone=zone,
                speaker=speaker,
                text=text,
                session_id=session_id,
                external_utterance_id=uid,
                replace_on_conflict=bool(uid and replaced),
            )
        return None

    def process_chunk(
        self,
        *,
        zone: str,
        utterances: Sequence[Mapping[str, str]],
        privacy: PrivacyState,
        persist_l1: bool = True,
    ) -> dict[str, Any]:
        """Run L1 -> L2 (topic-change + l2-update) and L2 -> L3 on topic switch via Gemma-4-12B."""
        if not privacy.allow_recording:
            # REMOTE_AUDIENCE or PRIVATE_MODE: scrub last ~60s from Redis + Postgres (DESIGN.md 1.2)
            self._scrub_recent_l1(zone, seconds=60)
            return {"recorded": False, "topic_changed": False, "l2_state": None, "l3_candidates": []}
        if not utterances:
            return {"recorded": False, "topic_changed": False, "l2_state": None, "l3_candidates": []}

        transcript = format_l1_lines(utterances)
        topic_changed = False
        l3_candidates: list[dict[str, Any]] = []

        # 1. If zone already has prior conversation context, check for topic switch BEFORE ingesting
        #    so L3 extraction only sees the closed thread and new L1 rows get the new session_id.
        with self._sessions_lock:
            existing = self.sessions.get(zone)
            existing_has_ctx = existing is not None and self._has_context(existing)
            summary = self._summarize_l2(existing.l2_state, existing.recent_lines) if existing_has_ctx and existing is not None else ""
        if existing_has_ctx and existing is not None:
            tc_resp = self.llm.run_skill(
                "l2-topic-change", {"summary": summary, "transcript": transcript}
            )
            tc = json.loads(tc_resp["choices"][0]["message"]["content"])
            if tc.get("topic_changed"):
                topic_changed = True
                # Close previous thread -> extract L3 candidates cleanly without new-topic utterances
                l3_candidates = self.extract_l3_candidates(existing)
                # Start fresh L2 session for the new topic before ingesting new utterances
                new_participants = list(dict.fromkeys(u["speaker"] for u in utterances))
                fresh = empty_l2_state(zone, new_participants)
                fresh["topic"] = tc.get("new_topic") or ""
                with self._sessions_lock:
                    self.sessions[zone] = ZoneSession(
                        session_id=f"l2:{zone}:{uuid.uuid4().hex[:8]}",
                        zone=zone,
                        l2_state=fresh,
                    )

        # 2. Persist new L1 utterances into Redis cache + Postgres under the active session_id
        utt_dts: list[dt.datetime] = []
        for u in utterances:
            u_ts = u.get("ts")
            u_dt = coerce_utc_datetime(u_ts)
            if u_dt is not None:
                utt_dts.append(u_dt)
            self.ingest_utterance(
                zone=zone,
                speaker=u["speaker"],
                text=u["text"],
                privacy=privacy,
                ts=float(u_ts) if isinstance(u_ts, (int, float)) else None,
                persist_l1=persist_l1,
                external_utterance_id=u.get("external_utterance_id") or u.get("utterance_id"),
            )

        with self._sessions_lock:
            sess = self._ensure_session(zone, [u["speaker"] for u in utterances])
            l2_snapshot = json.dumps(sess.l2_state, ensure_ascii=False)
            session_id = sess.session_id
            l2_started_at = min(utt_dts) if utt_dts else sess.started_at
            l2_updated_at = max(utt_dts) if utt_dts else sess.last_utterance_at

        # 3. Update L2 state (Gemma)
        upd_resp = self.llm.run_skill(
            "l2-update",
            {
                "l2_state": l2_snapshot,
                "transcript": transcript,
            },
        )
        new_l2 = json.loads(upd_resp["choices"][0]["message"]["content"])
        with self._sessions_lock:
            sess.l2_state = new_l2
            l2_summary_live = self._summarize_l2(sess.l2_state, sess.recent_lines)
        if self.hot_cache is not None and hasattr(self.hot_cache, "set_active_l2"):
            self.hot_cache.set_active_l2(
                zone=zone,
                session_id=session_id,
                summary=l2_summary_live,
                scope="HOUSEHOLD",
            )
        if self.pg is not None:
            l2_emb = None
            emb_text = l2_embedding_text(zone, new_l2)
            if emb_text and self.embedder is not None:
                try:
                    l2_emb = self.embedder.embed_passage(emb_text)
                except Exception:
                    l2_emb = None
            self._upsert_l2_with_dates(
                session_id=session_id,
                zone=zone,
                state=new_l2,
                embedding=l2_emb,
                started_at=l2_started_at,
                updated_at=l2_updated_at,
            )
            # Back-link L1 rows persisted by standalone L1Archiver (`persist_l1=False`) to this L2 session_id
            if not persist_l1 and hasattr(self.pg, "link_l1_to_l2_session"):
                ext_ids = [
                    str(u.get("external_utterance_id") or u.get("utterance_id"))
                    for u in utterances
                    if u.get("external_utterance_id") or u.get("utterance_id")
                ]
                if ext_ids:
                    try:
                        self.pg.link_l1_to_l2_session(session_id, external_utterance_ids=ext_ids)
                    except Exception:
                        pass

        return {
            "recorded": True,
            "session_id": session_id,
            "topic_changed": topic_changed,
            "l2_state": new_l2,
            "l3_candidates": l3_candidates,
        }

    def extract_l3_candidates(self, session: ZoneSession) -> list[dict[str, Any]]:
        """Run l3-facts on a closed conversation, apply Fail-Safe Private, and persist unconfirmed."""
        transcript = "\n".join(session.recent_lines)
        if not transcript.strip():
            return []
        participants = ", ".join(session.l2_state.get("participants", [])) or "domownicy"
        resp = self.llm.run_skill(
            "l3-facts", {"participants": participants, "transcript": transcript}
        )
        parsed = json.loads(resp["choices"][0]["message"]["content"])
        saved: list[dict[str, Any]] = []
        src_occurred_at = session.last_utterance_at or session.started_at or dt.datetime.now(dt.timezone.utc)
        for raw in parsed.get("facts", []):
            resolved = resolve_l3_fact_candidate(raw, transcript)
            owner = extract_source_speaker(resolved.get("source", "")) or "przemek"
            eff_date, date_src, norm_src_dt = resolve_l3_fact_dates(
                content=resolved["content"],
                source_occurred_at=src_occurred_at,
                llm_fact_date=raw.get("fact_date") if isinstance(raw, Mapping) else None,
            )
            if self.pg is not None:
                fact_id = self._save_l3_with_dates(
                    scope=resolved["scope"],
                    owner_id=owner,
                    category=resolved.get("category", "other"),
                    content=resolved["content"],
                    source=resolved["source"],
                    confirmed=False,
                    fact_date=eff_date,
                    fact_date_source=date_src,
                    source_occurred_at=norm_src_dt,
                )
                if fact_id and hasattr(self.pg, "set_l3_embedding"):
                    self.pg.set_l3_embedding(int(fact_id), self.embedder.embed_passage(resolved["content"]))
                if fact_id and hasattr(self.pg, "link_l3_to_l2_sources") and session.session_id:
                    try:
                        self.pg.link_l3_to_l2_sources(int(fact_id), [session.session_id], relation_type="extracted")
                    except Exception:
                        pass
                resolved["fact_id"] = fact_id
                resolved["fact_date"] = eff_date.isoformat()
                resolved["fact_date_source"] = date_src
            saved.append(resolved)
        return saved

    def _upsert_l2_with_dates(
        self,
        *,
        session_id: str,
        zone: str,
        state: dict[str, Any],
        embedding: Any = None,
        started_at: dt.datetime | None = None,
        updated_at: dt.datetime | None = None,
    ) -> None:
        if self.pg is None:
            return
        fn = self.pg.upsert_l2_state
        kw: dict[str, Any] = {"session_id": session_id, "zone": zone, "state": state, "embedding": embedding}
        try:
            sig = inspect.signature(fn)
            has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
            if started_at is not None and (has_varkw or "started_at" in sig.parameters):
                kw["started_at"] = started_at
            if updated_at is not None and (has_varkw or "updated_at" in sig.parameters):
                kw["updated_at"] = updated_at
        except (TypeError, ValueError):
            pass
        fn(**kw)

    def _save_l3_with_dates(self, **kwargs: Any) -> Any:
        if self.pg is None:
            return None
        fn = self.pg.save_l3_fact_candidate
        try:
            sig = inspect.signature(fn)
            has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
            if not has_varkw:
                kwargs = {k: v for k, v in kwargs.items() if k in sig.parameters}
        except (TypeError, ValueError):
            pass
        return fn(**kwargs)

    def _ensure_session(self, zone: str, participants: Sequence[str]) -> ZoneSession:
        sess = self.sessions.get(zone)
        if sess is None:
            sess = ZoneSession(
                session_id=f"l2:{zone}:{uuid.uuid4().hex[:8]}",
                zone=zone,
                l2_state=empty_l2_state(zone, list(dict.fromkeys(participants))),
            )
            self.sessions[zone] = sess
        return sess

    @staticmethod
    def _has_context(session: ZoneSession) -> bool:
        st = session.l2_state
        return bool(
            st.get("topic")
            or st.get("decisions")
            or st.get("tasks")
            or st.get("open_questions")
            or session.recent_lines
        )

    @staticmethod
    def _summarize_l2(state: Mapping[str, Any], recent_lines: Sequence[str] = ()) -> str:
        parts: list[str] = []
        if state.get("topic"):
            parts.append(f"Temat: {state['topic']}")
        if state.get("decisions"):
            parts.append("Ustalenia: " + "; ".join(str(d) for d in state["decisions"]))
        if state.get("tasks"):
            tasks_txt = "; ".join(
                f"{t.get('who', '')}: {t.get('what', '')}".strip(": ")
                for t in state["tasks"]
                if isinstance(t, Mapping)
            )
            if tasks_txt:
                parts.append("Zadania: " + tasks_txt)
        if state.get("open_questions"):
            parts.append("Otwarte kwestie: " + "; ".join(str(q) for q in state["open_questions"]))
        if not parts and recent_lines:
            parts.append("Wcześniejsza rozmowa: " + " | ".join(recent_lines[-4:]))
        return ". ".join(parts)
