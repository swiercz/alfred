"""PostgreSQL and Redis storage adapters for orchestrator Etap 0 (DESIGN.md 4.1, 4.2)."""

from __future__ import annotations

import json
import os
import time
from typing import Any, Mapping

from .egress import EgressRecord
from .embeddings import format_pgvector
from .persons import PersonProfile, PersonRegistry
from .privacy import L3Fact


def default_pg_dsn() -> str:
    return os.environ.get(
        "ALFRED_PG_DSN",
        "postgresql://alfred:alfred_local_dev@127.0.0.1:5432/alfred",
    )


class PostgresStore:
    """Thin psycopg2 repository for Etap 0 tables (persons, egress_log, actions_log, vault_access_log)."""

    def __init__(self, dsn: str | None = None) -> None:
        self.dsn = dsn or default_pg_dsn()

    def _connect(self):
        import psycopg2  # noqa: PLC0415

        return psycopg2.connect(self.dsn)

    def load_persons(self) -> PersonRegistry:
        """Load all person profiles from PostgreSQL into a PersonRegistry."""
        reg = PersonRegistry()
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT person_id, display_name, voice_access, relation, grammatical_gender,
                       name_forms, address_form, greet_by_name, notify_service
                FROM persons
                ORDER BY person_id
                """
            )
            for row in cur.fetchall():
                reg.add(
                    PersonProfile(
                        person_id=row[0],
                        display_name=row[1],
                        voice_access=row[2],
                        relation=row[3],
                        grammatical_gender=row[4],
                        name_forms=dict(row[5] or {}),
                        address_form=row[6],
                        greet_by_name=bool(row[7]),
                        notify_service=row[8],
                    )
                )
        return reg

    def upsert_person(self, profile: PersonProfile) -> None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO persons (
                    person_id, display_name, voice_access, relation, grammatical_gender,
                    name_forms, address_form, greet_by_name, notify_service
                ) VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s)
                ON CONFLICT (person_id) DO UPDATE SET
                    display_name = EXCLUDED.display_name,
                    voice_access = EXCLUDED.voice_access,
                    relation = EXCLUDED.relation,
                    grammatical_gender = EXCLUDED.grammatical_gender,
                    name_forms = EXCLUDED.name_forms,
                    address_form = EXCLUDED.address_form,
                    greet_by_name = EXCLUDED.greet_by_name,
                    notify_service = EXCLUDED.notify_service
                """,
                (
                    profile.person_id,
                    profile.display_name,
                    profile.voice_access,
                    profile.relation,
                    profile.grammatical_gender,
                    json.dumps(profile.name_forms, ensure_ascii=False),
                    profile.address_form,
                    profile.greet_by_name,
                    profile.notify_service,
                ),
            )

    def log_egress(self, rec: EgressRecord) -> None:
        """EgressGuard log_sink: persists metadata-only egress records (no payload content)."""
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO egress_log (
                    destination, model, purpose, bytes, tokens_in, tokens_out, blocked, block_reason
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    rec.destination,
                    rec.model,
                    rec.purpose,
                    rec.bytes_out,
                    rec.tokens_in,
                    rec.tokens_out,
                    rec.blocked,
                    rec.block_reason,
                ),
            )

    def log_action(
        self,
        *,
        requester_person_id: str | None,
        channel: str,
        tool: str,
        params_redacted: Mapping[str, Any],
        result: str,
        blocked: bool = False,
    ) -> None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO actions_log (
                    requester_person_id, channel, tool, params_redacted, result, blocked
                ) VALUES (%s, %s, %s, %s::jsonb, %s, %s)
                """,
                (
                    requester_person_id,
                    channel,
                    tool,
                    json.dumps(dict(params_redacted), ensure_ascii=False),
                    result,
                    blocked,
                ),
            )

    def log_vault_access(
        self,
        *,
        owner_id: str,
        record_type: str,
        record_id: int,
        accessor: str,
        purpose: str,
        channel: str,
    ) -> None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO vault_access_log (
                    owner_id, record_type, record_id, accessor, purpose, channel
                ) VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (owner_id, record_type, int(record_id), accessor, purpose, channel),
            )

    # --- L1 permanent STRICT_LOCAL archive ---

    def save_l1_utterance(
        self,
        *,
        zone: str,
        speaker: str,
        text: str,
        session_id: str | None = None,
        external_utterance_id: str | None = None,
        stt_model_fast: str | None = None,
        confidence: float | None = None,
        priority: str = "normal",
        node_id: str | None = None,
        audio_duration_ms: int | None = None,
    ) -> int:
        with self._connect() as conn, conn.cursor() as cur:
            if external_utterance_id:
                cur.execute(
                    """
                    INSERT INTO memory_l1 (
                        zone, speaker, text, text_fast, session_id, external_utterance_id,
                        stt_model_fast, confidence, priority, node_id, audio_duration_ms
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (external_utterance_id) WHERE external_utterance_id IS NOT NULL
                    DO UPDATE SET
                        text = COALESCE(memory_l1.text_refined, EXCLUDED.text),
                        text_fast = COALESCE(memory_l1.text_fast, EXCLUDED.text_fast)
                    RETURNING utterance_id
                    """,
                    (
                        zone,
                        speaker,
                        text,
                        text,
                        session_id,
                        external_utterance_id,
                        stt_model_fast,
                        confidence,
                        priority,
                        node_id,
                        audio_duration_ms,
                    ),
                )
            else:
                cur.execute(
                    """
                    INSERT INTO memory_l1 (zone, speaker, text, session_id)
                    VALUES (%s, %s, %s, %s)
                    RETURNING utterance_id
                    """,
                    (zone, speaker, text, session_id),
                )
            return int(cur.fetchone()[0])

    def apply_l1_refinement(
        self,
        *,
        external_utterance_id: str,
        text_refined: str,
        stt_model_refined: str,
        confidence: float | None = None,
    ) -> bool:
        """Apply accurate 2nd-pass STT text to an archived L1 utterance (also updates search_tsv)."""
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE memory_l1
                SET text = %s,
                    text_refined = %s,
                    stt_model_refined = %s,
                    confidence = COALESCE(%s, confidence)
                WHERE external_utterance_id = %s
                """,
                (text_refined, text_refined, stt_model_refined, confidence, external_utterance_id),
            )
            return cur.rowcount > 0

    def delete_recent_l1(self, *, zone: str, seconds: int = 60) -> int:
        """Delete recent L1 rows from PostgreSQL (used by F16 'zapomnij' and REMOTE_AUDIENCE ~60s scrub)."""
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                DELETE FROM memory_l1
                WHERE zone = %s AND ts >= NOW() - (%s * INTERVAL '1 second')
                """,
                (zone, int(seconds)),
            )
            return int(cur.rowcount)

    def search_memory_l3(
        self,
        query: str,
        *,
        limit: int = 8,
        include_unconfirmed: bool = False,
        query_embedding: list[float] | None = None,
    ) -> list[L3Fact]:
        """Hybrid search over memory_l3: Reciprocal Rank Fusion of GIN FTS + pgvector cosine similarity."""
        q = (query or "").strip()
        if not q and not query_embedding:
            return []
        conf_clause = "" if include_unconfirmed else "AND confirmed = TRUE"
        rrf_k = 60.0
        scores: dict[int, float] = {}
        facts_by_id: dict[int, L3Fact] = {}

        def _row_to_fact(r: tuple[Any, ...]) -> L3Fact:
            return L3Fact(
                fact_id=int(r[0]),
                scope=r[1],
                content=r[2],
                owner_id=r[3],
                category=r[4],
                flags=frozenset(r[5] or ()),
                known_to=frozenset(r[6] or ()),
                hidden_from=frozenset(r[7] or ()),
            )

        with self._connect() as conn, conn.cursor() as cur:
            # 1. Full-text search (GIN search_tsv + fallback stem ILIKE)
            fts_rows: list[tuple[Any, ...]] = []
            if q:
                cur.execute(
                    f"""
                    SELECT fact_id, scope, content, owner_id, category, flags, known_to, hidden_from
                    FROM memory_l3
                    WHERE search_tsv @@ plainto_tsquery('simple', %s)
                      {conf_clause}
                    ORDER BY ts_rank(search_tsv, plainto_tsquery('simple', %s)) DESC, created_at DESC
                    LIMIT %s
                    """,
                    (q, q, int(limit) * 2),
                )
                fts_rows = cur.fetchall()
                if not fts_rows:
                    words = sorted([w for w in q.split() if len(w) >= 4], key=len, reverse=True)
                    if words:
                        stem = words[0][: max(4, len(words[0]) - 2)]
                        cur.execute(
                            f"""
                            SELECT fact_id, scope, content, owner_id, category, flags, known_to, hidden_from
                            FROM memory_l3
                            WHERE content ILIKE %s
                              {conf_clause}
                            ORDER BY created_at DESC
                            LIMIT %s
                            """,
                            (f"%{stem}%", int(limit) * 2),
                        )
                        fts_rows = cur.fetchall()

            for rank, r in enumerate(fts_rows, start=1):
                fact = _row_to_fact(r)
                facts_by_id[fact.fact_id] = fact
                scores[fact.fact_id] = scores.get(fact.fact_id, 0.0) + 1.0 / (rrf_k + rank)

            # 2. Vector semantic search (pgvector HNSW cosine distance)
            if query_embedding:
                vec_lit = format_pgvector(query_embedding)
                cur.execute(
                    f"""
                    SELECT fact_id, scope, content, owner_id, category, flags, known_to, hidden_from
                    FROM memory_l3
                    WHERE embedding IS NOT NULL
                      {conf_clause}
                    ORDER BY embedding <=> %s::vector ASC
                    LIMIT %s
                    """,
                    (vec_lit, int(limit) * 2),
                )
                for rank, r in enumerate(cur.fetchall(), start=1):
                    fact = _row_to_fact(r)
                    facts_by_id[fact.fact_id] = fact
                    scores[fact.fact_id] = scores.get(fact.fact_id, 0.0) + 1.0 / (rrf_k + rank)

        ranked_ids = sorted(scores.keys(), key=lambda fid: scores[fid], reverse=True)[: int(limit)]
        return [facts_by_id[fid] for fid in ranked_ids]

    def set_l3_embedding(self, fact_id: int, embedding: list[float]) -> None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE memory_l3 SET embedding = %s::vector WHERE fact_id = %s",
                (format_pgvector(embedding), int(fact_id)),
            )

    # --- Knowledge Graph, Dreaming Jobs & Nightly Router Training Queue ---

    def recent_l2_summaries(
        self,
        *,
        days: int = 1,
        hours: int | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        with self._connect() as conn, conn.cursor() as cur:
            if hours is not None:
                cur.execute(
                    """
                    SELECT session_id, zone, active_topic, rolling_summary, updated_at
                    FROM memory_l2
                    WHERE updated_at >= NOW() - (%s * INTERVAL '1 hour')
                    ORDER BY updated_at ASC
                    LIMIT %s
                    """,
                    (int(hours), int(limit)),
                )
            else:
                cur.execute(
                    """
                    SELECT session_id, zone, active_topic, rolling_summary, updated_at
                    FROM memory_l2
                    WHERE updated_at >= NOW() - (%s * INTERVAL '1 day')
                    ORDER BY updated_at ASC
                    LIMIT %s
                    """,
                    (int(days), int(limit)),
                )
            def _format_l2_summary(raw: Any) -> str:
                if not raw:
                    return ""
                if isinstance(raw, str):
                    try:
                        parsed = json.loads(raw)
                    except ValueError:
                        return raw
                else:
                    parsed = raw
                if not isinstance(parsed, dict):
                    return str(raw)
                parts: list[str] = []
                if parsed.get("summary"):
                    parts.append(str(parsed["summary"]))
                if parsed.get("decisions"):
                    parts.append("Ustalenia: " + "; ".join(str(x) for x in parsed["decisions"]))
                if parsed.get("tasks"):
                    parts.append("Zadania: " + "; ".join(str(x) for x in parsed["tasks"]))
                if parsed.get("open_questions"):
                    parts.append("Otwarte pytania: " + "; ".join(str(x) for x in parsed["open_questions"]))
                return " ".join(parts)

            return [
                {
                    "session_id": r[0],
                    "zone": r[1],
                    "topic": r[2],
                    "summary": _format_l2_summary(r[3]),
                    "updated_at": r[4].isoformat() if r[4] else "",
                }
                for r in cur.fetchall()
            ]

    def recent_l3_facts(self, *, days: int = 90, limit: int = 200) -> list[L3Fact]:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT fact_id, scope, content, owner_id, category, flags, known_to, hidden_from
                FROM memory_l3
                WHERE created_at >= NOW() - (%s * INTERVAL '1 day')
                ORDER BY created_at DESC
                LIMIT %s
                """,
                (int(days), int(limit)),
            )
            return [
                L3Fact(
                    fact_id=int(r[0]),
                    scope=r[1],
                    content=r[2],
                    owner_id=r[3],
                    category=r[4],
                    flags=frozenset(r[5] or ()),
                    known_to=frozenset(r[6] or ()),
                    hidden_from=frozenset(r[7] or ()),
                )
                for r in cur.fetchall()
            ]

    def upsert_kg_entity(self, *, kind: str, name: str, aliases: list[str] | None = None, scope: str = "HOUSEHOLD") -> None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO kg_entities (kind, name, aliases, scope)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (kind, name) DO UPDATE SET
                    aliases = ARRAY(SELECT DISTINCT unnest(kg_entities.aliases || EXCLUDED.aliases)),
                    updated_at = NOW()
                """,
                (kind, name, list(aliases or []), scope),
            )

    def upsert_kg_relation(self, *, subject: str, predicate: str, obj: str, scope: str = "HOUSEHOLD") -> None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO kg_relations (subject_name, predicate, object_name, scope)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (subject_name, predicate, object_name) DO NOTHING
                """,
                (subject, predicate, obj, scope),
            )

    def record_kb_job(self, *, kind: str, lookback_days: int, stats: Mapping[str, Any], status: str = "done") -> int:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO kb_jobs (kind, lookback_days, stats, status, finished_at)
                VALUES (%s, %s, %s::jsonb, %s, NOW())
                RETURNING job_id
                """,
                (kind, int(lookback_days), json.dumps(dict(stats), ensure_ascii=False), status),
            )
            return int(cur.fetchone()[0])

    def enqueue_router_sample(self, query_text: str, predicted_label: str, confidence: float) -> None:
        """Queue an uncertain daytime query for nightly Gemma labeling (zero daytime LLM cost)."""
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO router_training_queue (query_text, predicted_label, confidence)
                VALUES (%s, %s, %s)
                """,
                (query_text, predicted_label, float(confidence)),
            )

    def pop_pending_router_samples(self, *, limit: int = 50) -> list[tuple[int, str]]:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, query_text FROM router_training_queue
                WHERE processed = FALSE
                ORDER BY ts ASC
                LIMIT %s
                """,
                (int(limit),),
            )
            return [(int(r[0]), str(r[1])) for r in cur.fetchall()]

    def mark_router_sample_processed(self, sample_id: int) -> None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("UPDATE router_training_queue SET processed = TRUE WHERE id = %s", (int(sample_id),))

    def save_router_example(self, query_text: str, label: str, *, source: str = "gemma") -> None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO router_training_examples (query_text, label, source) VALUES (%s, %s, %s)",
                (query_text, label, source),
            )

    def load_router_examples(self) -> list[tuple[str, str, str]]:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT query_text, label, source FROM router_training_examples ORDER BY id ASC")
            return [(str(r[0]), str(r[1]), str(r[2])) for r in cur.fetchall()]

    def delete_l1_recent(self, zone: str, *, seconds: int = 60) -> int:
        """Delete recent L1 utterances in a zone (F16 'zapomnij' / REMOTE_AUDIENCE ~60s scrub)."""
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                DELETE FROM memory_l1
                WHERE zone = %s AND ts >= NOW() - (%s * INTERVAL '1 second')
                """,
                (zone, int(seconds)),
            )
            return int(cur.rowcount)

    # --- L2 rolling conversation state ---

    def upsert_l2_state(
        self,
        *,
        session_id: str,
        zone: str,
        state: Mapping[str, Any],
    ) -> None:
        """Persist L2 state permanently in PostgreSQL (expires_at = NULL)."""
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO memory_l2 (
                    session_id, zone, participants, active_topic, positions, rolling_summary, expires_at
                ) VALUES (%s, %s, %s::jsonb, %s, %s::jsonb, %s, NULL)
                ON CONFLICT (session_id) DO UPDATE SET
                    updated_at = NOW(),
                    participants = EXCLUDED.participants,
                    active_topic = EXCLUDED.active_topic,
                    positions = EXCLUDED.positions,
                    rolling_summary = EXCLUDED.rolling_summary
                """,
                (
                    session_id,
                    zone,
                    json.dumps(state.get("participants", []), ensure_ascii=False),
                    str(state.get("topic") or state.get("active_topic") or ""),
                    json.dumps(state.get("positions", []), ensure_ascii=False),
                    json.dumps(
                        {
                            "decisions": state.get("decisions", []),
                            "tasks": state.get("tasks", []),
                            "open_questions": state.get("open_questions", []),
                            **(
                                {"summary": str(state.get("summary") or state.get("rolling_summary"))}
                                if (state.get("summary") or state.get("rolling_summary"))
                                else {}
                            ),
                        },
                        ensure_ascii=False,
                    ),
                ),
            )

    def get_l2_state(self, session_id: str) -> dict[str, Any] | None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT zone, participants, active_topic, positions, rolling_summary
                FROM memory_l2 WHERE session_id = %s
                """,
                (session_id,),
            )
            row = cur.fetchone()
            if not row:
                return None
            summary = json.loads(row[4]) if row[4] else {}
            return {
                "zone": row[0],
                "participants": list(row[1] or []),
                "topic": row[2] or "",
                "decisions": list(summary.get("decisions", [])),
                "tasks": list(summary.get("tasks", [])),
                "open_questions": list(summary.get("open_questions", [])),
                "positions": list(row[3] or []),
            }

    # --- L3 long-term fact candidates ---

    def save_l3_fact_candidate(
        self,
        *,
        scope: str,
        owner_id: str,
        category: str,
        content: str,
        source: str,
        flags: list[str] | None = None,
        known_to: list[str] | None = None,
        hidden_from: list[str] | None = None,
        confirmed: bool = False,
    ) -> int:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO memory_l3 (
                    scope, flags, known_to, hidden_from, owner_id, category, content, source, confirmed
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING fact_id
                """,
                (
                    scope,
                    list(flags or []),
                    list(known_to or []),
                    list(hidden_from or []),
                    owner_id,
                    category,
                    content,
                    source,
                    bool(confirmed),
                ),
            )
            return int(cur.fetchone()[0])

    def delete_recent_l1(self, *, zone: str, seconds: int = 60) -> int:
        """Delete recent L1 rows from PostgreSQL (used by F16 'zapomnij' and REMOTE_AUDIENCE ~60s scrub)."""
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                DELETE FROM memory_l1
                WHERE zone = %s AND ts >= NOW() - (%s * INTERVAL '1 second')
                """,
                (zone, int(seconds)),
            )
            return int(cur.rowcount)

    def search_memory_l3(
        self,
        query: str,
        *,
        limit: int = 8,
        include_unconfirmed: bool = False,
        query_embedding: list[float] | None = None,
    ) -> list[L3Fact]:
        """Hybrid search over memory_l3: Reciprocal Rank Fusion of GIN FTS + pgvector cosine similarity."""
        q = (query or "").strip()
        if not q and not query_embedding:
            return []
        conf_clause = "" if include_unconfirmed else "AND confirmed = TRUE"
        rrf_k = 60.0
        scores: dict[int, float] = {}
        facts_by_id: dict[int, L3Fact] = {}

        def _row_to_fact(r: tuple[Any, ...]) -> L3Fact:
            return L3Fact(
                fact_id=int(r[0]),
                scope=r[1],
                content=r[2],
                owner_id=r[3],
                category=r[4],
                flags=frozenset(r[5] or ()),
                known_to=frozenset(r[6] or ()),
                hidden_from=frozenset(r[7] or ()),
            )

        with self._connect() as conn, conn.cursor() as cur:
            # 1. Full-text search (GIN search_tsv + fallback stem ILIKE)
            fts_rows: list[tuple[Any, ...]] = []
            if q:
                cur.execute(
                    f"""
                    SELECT fact_id, scope, content, owner_id, category, flags, known_to, hidden_from
                    FROM memory_l3
                    WHERE search_tsv @@ plainto_tsquery('simple', %s)
                      {conf_clause}
                    ORDER BY ts_rank(search_tsv, plainto_tsquery('simple', %s)) DESC, created_at DESC
                    LIMIT %s
                    """,
                    (q, q, int(limit) * 2),
                )
                fts_rows = cur.fetchall()
                if not fts_rows:
                    words = sorted([w for w in q.split() if len(w) >= 4], key=len, reverse=True)
                    if words:
                        stem = words[0][: max(4, len(words[0]) - 2)]
                        cur.execute(
                            f"""
                            SELECT fact_id, scope, content, owner_id, category, flags, known_to, hidden_from
                            FROM memory_l3
                            WHERE content ILIKE %s
                              {conf_clause}
                            ORDER BY created_at DESC
                            LIMIT %s
                            """,
                            (f"%{stem}%", int(limit) * 2),
                        )
                        fts_rows = cur.fetchall()

            for rank, r in enumerate(fts_rows, start=1):
                fact = _row_to_fact(r)
                facts_by_id[fact.fact_id] = fact
                scores[fact.fact_id] = scores.get(fact.fact_id, 0.0) + 1.0 / (rrf_k + rank)

            # 2. Vector semantic search (pgvector HNSW cosine distance)
            if query_embedding:
                vec_lit = format_pgvector(query_embedding)
                cur.execute(
                    f"""
                    SELECT fact_id, scope, content, owner_id, category, flags, known_to, hidden_from
                    FROM memory_l3
                    WHERE embedding IS NOT NULL
                      {conf_clause}
                    ORDER BY embedding <=> %s::vector ASC
                    LIMIT %s
                    """,
                    (vec_lit, int(limit) * 2),
                )
                for rank, r in enumerate(cur.fetchall(), start=1):
                    fact = _row_to_fact(r)
                    facts_by_id[fact.fact_id] = fact
                    scores[fact.fact_id] = scores.get(fact.fact_id, 0.0) + 1.0 / (rrf_k + rank)

        ranked_ids = sorted(scores.keys(), key=lambda fid: scores[fid], reverse=True)[: int(limit)]
        return [facts_by_id[fid] for fid in ranked_ids]

    def set_l3_embedding(self, fact_id: int, embedding: list[float]) -> None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE memory_l3 SET embedding = %s::vector WHERE fact_id = %s",
                (format_pgvector(embedding), int(fact_id)),
            )

    # --- Knowledge Graph, Dreaming Jobs & Nightly Router Training Queue ---

    def recent_l2_summaries(
        self,
        *,
        days: int = 1,
        hours: int | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        with self._connect() as conn, conn.cursor() as cur:
            if hours is not None:
                cur.execute(
                    """
                    SELECT session_id, zone, active_topic, rolling_summary, updated_at
                    FROM memory_l2
                    WHERE updated_at >= NOW() - (%s * INTERVAL '1 hour')
                    ORDER BY updated_at ASC
                    LIMIT %s
                    """,
                    (int(hours), int(limit)),
                )
            else:
                cur.execute(
                    """
                    SELECT session_id, zone, active_topic, rolling_summary, updated_at
                    FROM memory_l2
                    WHERE updated_at >= NOW() - (%s * INTERVAL '1 day')
                    ORDER BY updated_at ASC
                    LIMIT %s
                    """,
                    (int(days), int(limit)),
                )
            def _format_l2_summary(raw: Any) -> str:
                if not raw:
                    return ""
                if isinstance(raw, str):
                    try:
                        parsed = json.loads(raw)
                    except ValueError:
                        return raw
                else:
                    parsed = raw
                if not isinstance(parsed, dict):
                    return str(raw)
                parts: list[str] = []
                if parsed.get("summary"):
                    parts.append(str(parsed["summary"]))
                if parsed.get("decisions"):
                    parts.append("Ustalenia: " + "; ".join(str(x) for x in parsed["decisions"]))
                if parsed.get("tasks"):
                    parts.append("Zadania: " + "; ".join(str(x) for x in parsed["tasks"]))
                if parsed.get("open_questions"):
                    parts.append("Otwarte pytania: " + "; ".join(str(x) for x in parsed["open_questions"]))
                return " ".join(parts)

            return [
                {
                    "session_id": r[0],
                    "zone": r[1],
                    "topic": r[2],
                    "summary": _format_l2_summary(r[3]),
                    "updated_at": r[4].isoformat() if r[4] else "",
                }
                for r in cur.fetchall()
            ]

    def recent_l3_facts(self, *, days: int = 90, limit: int = 200) -> list[L3Fact]:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT fact_id, scope, content, owner_id, category, flags, known_to, hidden_from
                FROM memory_l3
                WHERE created_at >= NOW() - (%s * INTERVAL '1 day')
                ORDER BY created_at DESC
                LIMIT %s
                """,
                (int(days), int(limit)),
            )
            return [
                L3Fact(
                    fact_id=int(r[0]),
                    scope=r[1],
                    content=r[2],
                    owner_id=r[3],
                    category=r[4],
                    flags=frozenset(r[5] or ()),
                    known_to=frozenset(r[6] or ()),
                    hidden_from=frozenset(r[7] or ()),
                )
                for r in cur.fetchall()
            ]

    def upsert_kg_entity(self, *, kind: str, name: str, aliases: list[str] | None = None, scope: str = "HOUSEHOLD") -> None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO kg_entities (kind, name, aliases, scope)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (kind, name) DO UPDATE SET
                    aliases = ARRAY(SELECT DISTINCT unnest(kg_entities.aliases || EXCLUDED.aliases)),
                    updated_at = NOW()
                """,
                (kind, name, list(aliases or []), scope),
            )

    def upsert_kg_relation(self, *, subject: str, predicate: str, obj: str, scope: str = "HOUSEHOLD") -> None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO kg_relations (subject_name, predicate, object_name, scope)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (subject_name, predicate, object_name) DO NOTHING
                """,
                (subject, predicate, obj, scope),
            )

    def record_kb_job(self, *, kind: str, lookback_days: int, stats: Mapping[str, Any], status: str = "done") -> int:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO kb_jobs (kind, lookback_days, stats, status, finished_at)
                VALUES (%s, %s, %s::jsonb, %s, NOW())
                RETURNING job_id
                """,
                (kind, int(lookback_days), json.dumps(dict(stats), ensure_ascii=False), status),
            )
            return int(cur.fetchone()[0])

    def enqueue_router_sample(self, query_text: str, predicted_label: str, confidence: float) -> None:
        """Queue an uncertain daytime query for nightly Gemma labeling (zero daytime LLM cost)."""
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO router_training_queue (query_text, predicted_label, confidence)
                VALUES (%s, %s, %s)
                """,
                (query_text, predicted_label, float(confidence)),
            )

    def pop_pending_router_samples(self, *, limit: int = 50) -> list[tuple[int, str]]:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, query_text FROM router_training_queue
                WHERE processed = FALSE
                ORDER BY ts ASC
                LIMIT %s
                """,
                (int(limit),),
            )
            return [(int(r[0]), str(r[1])) for r in cur.fetchall()]

    def mark_router_sample_processed(self, sample_id: int) -> None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("UPDATE router_training_queue SET processed = TRUE WHERE id = %s", (int(sample_id),))

    def save_router_example(self, query_text: str, label: str, *, source: str = "gemma") -> None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO router_training_examples (query_text, label, source) VALUES (%s, %s, %s)",
                (query_text, label, source),
            )

    def load_router_examples(self) -> list[tuple[str, str, str]]:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT query_text, label, source FROM router_training_examples ORDER BY id ASC")
            return [(str(r[0]), str(r[1]), str(r[2])) for r in cur.fetchall()]


class RedisL1Stream:
    """Durable event-driven IPC (Redis Streams) from ASR/transcription to orchestrator workers."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 6379,
        stream_key: str = "stream:l1_transcripts",
        group: str = "orchestrator",
    ) -> None:
        import redis  # noqa: PLC0415

        self._r = redis.Redis(host=host, port=port, decode_responses=True)
        self.stream_key = stream_key
        self.group = group

    def ensure_group(self) -> None:
        import redis  # noqa: PLC0415

        try:
            self._r.xgroup_create(self.stream_key, self.group, id="0", mkstream=True)
        except redis.ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    def publish(
        self,
        *,
        zone: str,
        speaker: str,
        text: str,
        ts: float | None = None,
        utterance_id: str | None = None,
        event: str = "utterance_draft",
        stt_model: str | None = None,
        confidence: float | None = None,
        priority: str = "normal",
        node_id: str | None = None,
        duration_ms: int | None = None,
    ) -> str:
        """Producer (ASR): append a new utterance event to the Redis Stream."""
        fields: dict[str, str] = {
            "event": event,
            "zone": zone,
            "speaker": speaker,
            "text": text,
            "priority": priority,
            "ts": str(time.time() if ts is None else ts),
        }
        if utterance_id:
            fields["utterance_id"] = utterance_id
        if stt_model:
            fields["stt_model"] = stt_model
        if confidence is not None:
            fields["confidence"] = f"{float(confidence):.4f}"
        if node_id:
            fields["node_id"] = node_id
        if duration_ms is not None:
            fields["duration_ms"] = str(int(duration_ms))
        return str(self._r.xadd(self.stream_key, fields, maxlen=20000, approximate=True))

    def publish_refined(
        self,
        *,
        utterance_id: str,
        zone: str,
        speaker: str,
        text: str,
        stt_model: str,
        confidence: float | None = None,
        ts: float | None = None,
    ) -> str:
        """Publish 2nd-pass accurate STT refinement for an existing utterance_id."""
        return self.publish(
            zone=zone,
            speaker=speaker,
            text=text,
            ts=ts,
            utterance_id=utterance_id,
            event="utterance_refined",
            stt_model=stt_model,
            confidence=confidence,
        )

    def read_batch(
        self,
        consumer: str = "memory-worker-1",
        *,
        count: int = 20,
        block_ms: int = 1000,
    ) -> list[tuple[str, dict[str, str]]]:
        """Consumer (Orchestrator): block for new utterance events in the consumer group."""
        self.ensure_group()
        resp = self._r.xreadgroup(
            self.group, consumer, {self.stream_key: ">"}, count=count, block=block_ms
        )
        if not resp:
            return []
        return list(resp[0][1])

    def ack(self, *entry_ids: str) -> int:
        if not entry_ids:
            return 0
        return int(self._r.xack(self.stream_key, self.group, *entry_ids))


class RedisL1Buffer:
    """RAM-only L1 transcript buffer backed by redis-l1 (port 6380, no disk persistence)."""

    def __init__(self, host: str = "127.0.0.1", port: int = 6380, ttl_seconds: int = 1800) -> None:
        import redis  # noqa: PLC0415

        self._r = redis.Redis(host=host, port=port, decode_responses=True)
        self.ttl_seconds = ttl_seconds

    def ping(self) -> bool:
        return bool(self._r.ping())

    def append_utterance(self, zone: str, speaker: str, text: str, *, ts: float | None = None) -> None:
        now = time.time() if ts is None else ts
        key = f"l1:{zone}"
        payload = json.dumps({"ts": now, "speaker": speaker, "text": text}, ensure_ascii=False)
        pipe = self._r.pipeline()
        pipe.zadd(key, {payload: now})
        pipe.expire(key, self.ttl_seconds)
        pipe.execute()

    def recent_utterances(self, zone: str, *, window_seconds: int = 300) -> list[dict[str, Any]]:
        cutoff = time.time() - window_seconds
        rows = self._r.zrangebyscore(f"l1:{zone}", cutoff, "+inf")
        return [json.loads(r) for r in rows]

    def forget_last(self, zone: str, *, seconds: int = 60) -> int:
        """Delete recent utterances from L1 (used for REMOTE_AUDIENCE ~60s scrub and F16 'zapomnij')."""
        cutoff = time.time() - seconds
        return int(self._r.zremrangebyscore(f"l1:{zone}", cutoff, "+inf"))

    def clear_zone(self, zone: str) -> None:
        self._r.delete(f"l1:{zone}")
