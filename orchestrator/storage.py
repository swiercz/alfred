"""PostgreSQL and Redis storage adapters for orchestrator Etap 0 (DESIGN.md 4.1, 4.2)."""

from __future__ import annotations

import json
import os
import time
from typing import Any, Mapping

from .egress import EgressRecord
from .persons import PersonProfile, PersonRegistry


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
