"""PostgreSQL and Redis storage adapters for orchestrator Etap 0 (DESIGN.md 4.1, 4.2)."""

from __future__ import annotations

import atexit
import contextlib
import datetime as dt
import hashlib
import json
import logging
import os
import re
import threading
import time
import unicodedata
from typing import Any, Callable, Iterator, Mapping, Sequence

from .egress import EgressRecord
from .embeddings import format_pgvector
from .persons import (
    PersonProfile,
    PersonRegistry,
    normalize_messenger_id,
    normalize_phone,
    normalize_whatsapp_id,
    phone_digits,
    strip_bridge_suffix,
)
from .privacy import L3Fact
from .temporal import coerce_utc_datetime, parse_iso_date, resolve_l3_fact_dates

log = logging.getLogger("alfred.storage")


def default_pg_dsn() -> str:
    return os.environ.get(
        "ALFRED_PG_DSN",
        "postgresql://alfred:alfred_local_dev@127.0.0.1:5432/alfred",
    )


def message_content_hash(content: str) -> str:
    """Stable normalized SHA-256 prefix of message body for cross-pairing & export deduplication."""
    norm = re.sub(r"^\*\s+", "", (content or "").strip())
    norm = re.sub(r"\s+", " ", norm).strip().lower()
    if not norm:
        return ""
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:24]


# Polish stopwords, question words, generic verbs & bridge cue nouns excluded from stem fallback
# so broad questions ("Jaka jest powierzchnia Polski?", "Gdzie warto pojechać na ferie?") never
# match unrelated WhatsApp messages on generic substrings like "jaka", "wart" (-> "otwarte"), etc.
_POLISH_SEARCH_STOPWORDS: frozenset[str] = frozenset(
    {
        "albo", "bardzo", "będzie", "będę", "będą", "była", "było", "były", "być", "chcę", "chcemy",
        "czacie", "czat", "czego", "czemu", "czym", "dlaczego", "dobra", "dobrze", "dzis", "dzisiaj",
        "dziś", "facebook", "facebooku", "gdzie", "jaka", "jaki", "jakich", "jakie", "jakiej", "jakim",
        "jako", "jaką", "jechać", "jeden", "jedna", "jedno", "jego", "jesteś", "jestem", "jest",
        "jeszcze", "jutro", "kiedy", "kilka", "kogo", "komu", "który", "która", "które", "których",
        "kupić", "lepiej", "ludzi", "mamy", "masz", "messenger", "messengerze", "mieszka", "miesiąc",
        "miesiącu", "między", "mnie", "mniej", "moje", "mojej", "może", "można", "należy", "napisał",
        "napisała", "nasz", "nasza", "nasze", "naszej", "najlepiej", "niech", "nigdy", "oraz", "osób",
        "ostatnio", "pisał", "pisała", "pisali", "plan", "planach", "plany", "pojechać", "pokaż",
        "polecasz", "polecisz", "powiedz", "przed", "przez", "przeczytaj", "proszę", "roku", "siebie",
        "signal", "signalu", "sobie", "sprawdź", "taki", "taka", "takie", "tamten", "tamtą", "tego",
        "temu", "teraz", "trzeba", "tutaj", "twoje", "tych", "tydzień", "tylko", "warto", "wczoraj",
        "whatsapp", "whatsappie", "whatsap", "wiadomość", "wiadomości", "więc", "więcej", "wszystko",
        "wysłał", "wysłała", "zrobić", "żeby",
    }
)


_SHORT_DOMAIN_TOKENS = frozenset(
    {"gaz", "lek", "zus", "nip", "pit", "vat", "kot", "dom", "syn", "pin", "lpg", "oc", "ac"}
)


def _extract_search_tokens(query: str, *, min_len: int = 4) -> list[str]:
    """Return deduplicated, meaningful Polish search tokens (longest first), excluding stopwords."""
    raw = re.findall(r"[a-ząćęłńóśźż0-9]+", (query or "").lower())
    seen: set[str] = set()
    out: list[str] = []
    for tok in raw:
        if (len(tok) < min_len and tok not in _SHORT_DOMAIN_TOKENS) or tok in _POLISH_SEARCH_STOPWORDS or tok in seen:
            continue
        seen.add(tok)
        out.append(tok)
    out.sort(key=len, reverse=True)
    return out


def _polish_word_stem(tok: str) -> str:
    """Light inflection-tolerant Polish stem (min 4 chars) safe for PostgreSQL `\\m` word-start regex."""
    if len(tok) <= 4:
        return tok
    if len(tok) == 5:
        return tok[:4]
    return tok[: max(4, len(tok) - 2)]


def format_l2_rolling_summary(raw: Any) -> str:
    """Format stored `memory_l2.rolling_summary` JSON/text into a compact Polish human-readable summary."""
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
        t_items: list[str] = []
        for x in parsed["tasks"]:
            if isinstance(x, Mapping):
                who = str(x.get("who") or "").strip()
                what = str(x.get("what") or "").strip()
                when = str(x.get("when") or "").strip()
                piece = f"{who}: {what}".strip(": ")
                if when:
                    piece = f"{piece} ({when})"
                if piece:
                    t_items.append(piece)
            elif x:
                t_items.append(str(x))
        if t_items:
            parts.append("Zadania: " + "; ".join(t_items))
    if parsed.get("open_questions"):
        parts.append("Otwarte pytania: " + "; ".join(str(x) for x in parsed["open_questions"]))
    return " ".join(parts)


def l2_embedding_text(zone: str, state: Mapping[str, Any]) -> str:
    """Build concise Polish text for embedding an L2 conversation thread into pgvector (1024-dim)."""
    parts: list[str] = []
    topic = str(state.get("topic") or state.get("active_topic") or "").strip()
    if topic:
        parts.append(f"Temat: {topic}")
    if zone:
        parts.append(f"Strefa: {zone}")
    participants = [str(p).strip() for p in (state.get("participants") or []) if str(p).strip()]
    if participants:
        parts.append("Uczestnicy: " + ", ".join(participants))
    summ = format_l2_rolling_summary(state)
    if summ:
        parts.append(summ)
    positions = state.get("positions") or []
    pos_txt = "; ".join(
        f"{p.get('who', '')}: {p.get('stance', '')}".strip(": ")
        for p in positions
        if isinstance(p, Mapping) and (p.get("who") or p.get("stance"))
    )
    if pos_txt:
        parts.append("Stanowiska: " + pos_txt)
    return ". ".join(parts)


_SQL_WRITE_PREFIX_RE = re.compile(r"^\s*(?:WITH\b[\s\S]*?\b)?(INSERT|UPDATE|DELETE|TRUNCATE)\b", re.IGNORECASE)
_CACHE_TABLE_LAYERS: tuple[tuple[str, str], ...] = (
    ("kg_entities", "kg"),
    ("kg_relations", "kg"),
    ("kg_entity_links", "kg"),
    ("kg_duplicate_ignores", "kg"),
    ("memory_l3", "l3"),
    ("memory_l3_sources", "l3"),
    ("memory_l2", "l2"),
    ("proactive_reminders", "agenda"),
    ("message_digests", "agenda"),
    ("calendar_sources", "agenda"),
    ("calendar_accounts", "agenda"),
    ("persons", "persons"),
)
_CORE_HOUSEHOLD_ENTITY_NAMES = frozenset({"przemek", "marta", "romek"})


def _parse_pgvector_text(raw: Any) -> list[float] | None:
    """Parse PostgreSQL pgvector text representation `[0.1,-0.2,...]` into float list."""
    if raw is None:
        return None
    if isinstance(raw, (list, tuple)):
        return [float(x) for x in raw]
    s = str(raw).strip()
    if len(s) < 3 or s[0] != "[" or s[-1] != "]":
        return None
    try:
        return [float(x) for x in s[1:-1].split(",") if x]
    except ValueError:
        return None


class _MutationTrackingCursor:
    """Thin transparent cursor proxy that tracks mutated tables inside a transaction for post-commit cache invalidation."""

    __slots__ = ("_cur", "_touched")

    def __init__(self, cur: Any, touched: set[str]) -> None:
        self._cur = cur
        self._touched = touched

    def _inspect_sql(self, query: Any, *, rowcount: int | None = None) -> None:
        if not isinstance(query, str):
            return
        m = _SQL_WRITE_PREFIX_RE.match(query)
        if not m:
            return
        verb = (m.group(1) or "").upper()
        # Avoid busting Redis caches on no-op UPDATE/DELETE statements (e.g. expire_stale_tasks touching 0 rows!)
        if verb in ("UPDATE", "DELETE") and rowcount == 0:
            return
        low = query.lower()
        for tbl, layer in _CACHE_TABLE_LAYERS:
            if tbl in low:
                self._touched.add(layer)

    def execute(self, query: Any, vars: Any = None) -> Any:
        res = self._cur.execute(query) if vars is None else self._cur.execute(query, vars)
        self._inspect_sql(query, rowcount=getattr(self._cur, "rowcount", None))
        return res

    def executemany(self, query: Any, vars_list: Any) -> Any:
        res = self._cur.executemany(query, vars_list)
        self._inspect_sql(query, rowcount=getattr(self._cur, "rowcount", None))
        return res

    def __iter__(self):
        return iter(self._cur)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._cur, name)


class PostgresStore:
    """Pooled psycopg2 repository for Alfred tables with automatic post-commit Redis cache invalidation."""

    def __init__(
        self,
        dsn: str | None = None,
        *,
        pool_min: int = 1,
        pool_max: int = 16,
        cache_invalidator: Callable[[set[str]], None] | None = None,
    ) -> None:
        self.dsn = dsn or default_pg_dsn()
        self._pool_min = max(1, int(pool_min))
        self._pool_max = max(self._pool_min, int(pool_max))
        self._pool: Any = None
        self._pool_lock = threading.Lock()
        self._pool_sem = threading.BoundedSemaphore(self._pool_max)
        self._cache_invalidator = cache_invalidator
        self._bridge_ts_cache: dict[str, tuple[float, dict[str, dt.datetime]]] = {}
        self._bridge_ident_cache: dict[str, tuple[float, dict[str, dict[str, str]], dict[str, dict[str, str]]]] = {}
        self._lid_map_cache: tuple[float, dict[str, str]] | None = None
        self._res_bridge_cache: tuple[float, str, dict[str, Any]] | None = None
        atexit.register(self.close)

    def set_cache_invalidator(self, fn: Callable[[set[str]], None] | None) -> None:
        """Attach a post-commit cache invalidation callback receiving mutated layer names (`kg`, `l3`, `l2`, `agenda`, `persons`)."""
        self._cache_invalidator = fn

    def _get_pool(self):
        if self._pool is not None:
            return self._pool
        with self._pool_lock:
            if self._pool is None:
                from psycopg2 import pool as pg_pool  # noqa: PLC0415

                self._pool = pg_pool.ThreadedConnectionPool(
                    self._pool_min,
                    self._pool_max,
                    self.dsn,
                    connect_timeout=5,
                )
        return self._pool

    def _connect(self):
        import psycopg2  # noqa: PLC0415

        return psycopg2.connect(self.dsn, connect_timeout=5)

    def _acquire_conn(self):
        # Preserve backwards-compatibility when tests monkeypatch `pg._connect` on an instance
        if "_connect" in self.__dict__:
            return None, self._connect()
        if not self._pool_sem.acquire(timeout=15.0):
            raise TimeoutError("PostgreSQL connection pool semaphore timed out after 15s")
        try:
            pool = self._get_pool()
            conn = pool.getconn()
            # Drop dead/closed connections transparently and re-acquire once
            if getattr(conn, "closed", 0):
                try:
                    pool.putconn(conn, close=True)
                except Exception:
                    pass
                conn = pool.getconn()
            return pool, conn
        except Exception:
            self._pool_sem.release()
            raise

    def close(self) -> None:
        with self._pool_lock:
            p = self._pool
            self._pool = None
        if p is not None:
            try:
                p.closeall()
            except Exception:
                pass

    @contextlib.contextmanager
    def _tx(self) -> Iterator[Any]:
        """Borrow a pooled PostgreSQL connection, run an atomic transaction, and notify cache invalidator on commit."""
        pool, conn = self._acquire_conn()
        broken = False
        touched: set[str] = set()
        try:
            with conn:
                with conn.cursor() as raw_cur:
                    cur = _MutationTrackingCursor(raw_cur, touched) if self._cache_invalidator is not None else raw_cur
                    yield cur
        except Exception:
            if getattr(conn, "closed", 0):
                broken = True
            else:
                try:
                    conn.rollback()
                except Exception:
                    broken = True
            raise
        finally:
            if pool is None:
                try:
                    conn.close()
                except Exception:
                    pass
            else:
                try:
                    pool.putconn(conn, close=broken)
                except Exception:
                    try:
                        conn.close()
                    except Exception:
                        pass
                finally:
                    self._pool_sem.release()
        if touched and self._cache_invalidator is not None:
            try:
                self._cache_invalidator(touched)
            except Exception as exc:
                log.debug("Post-commit cache invalidation skipped: %s", exc)

    def load_persons(self) -> PersonRegistry:
        """Load all person profiles & messaging identity mappings from PostgreSQL into a PersonRegistry."""
        reg = PersonRegistry()
        with self._tx() as cur:
            cur.execute(
                """
                SELECT person_id, display_name, voice_access, relation, grammatical_gender,
                       name_forms, address_form, greet_by_name, notify_service,
                       phone_number, phone_numbers, signal_id, whatsapp_ids,
                       messenger_ids, messenger_names, aliases, notes
                FROM persons
                ORDER BY
                    CASE WHEN person_id IN ('przemek', 'marta') THEN 0 WHEN relation IN ('syn', 'dziecko', 'child') THEN 1 ELSE 2 END,
                    display_name ASC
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
                        phone_number=row[9],
                        phone_numbers=tuple(row[10] or ()),
                        signal_id=row[11],
                        whatsapp_ids=tuple(row[12] or ()),
                        messenger_ids=tuple(row[13] or ()),
                        messenger_names=tuple(row[14] or ()),
                        aliases=tuple(row[15] or ()),
                        notes=str(row[16] or ""),
                    )
                )
        return reg

    def list_persons_with_stats(self) -> list[dict[str, Any]]:
        """List all persons in directory enriched with mapped message counts per platform."""
        reg = self.load_persons()
        counts_by_person: dict[str, dict[str, int]] = {}
        with self._tx() as cur:
            cur.execute(
                """
                SELECT sender_person_id, platform, COUNT(*)
                FROM messages_archive
                WHERE sender_person_id IS NOT NULL
                GROUP BY sender_person_id, platform
                """
            )
            for pid, plat, cnt in cur.fetchall():
                d = counts_by_person.setdefault(str(pid), {"whatsapp": 0, "messenger": 0, "signal": 0, "total": 0})
                d[str(plat)] = int(cnt)
                d["total"] += int(cnt)
            # Link each person to their matching Knowledge Graph `person` entity (if present)
            kg_by_key: dict[str, tuple[int, str]] = {}
            cur.execute("SELECT entity_id, name, aliases FROM kg_entities WHERE kind = 'person'")
            for eid, ename, ealiases in cur.fetchall():
                en = str(ename or "").strip()
                if en:
                    kg_by_key.setdefault(en.lower(), (int(eid), en))
                for al in (ealiases or []):
                    als = str(al or "").strip().lower()
                    if als:
                        kg_by_key.setdefault(als, (int(eid), en))
        out: list[dict[str, Any]] = []
        for p in reg.all():
            item = p.to_dict()
            item["message_counts"] = counts_by_person.get(
                p.person_id, {"whatsapp": 0, "messenger": 0, "signal": 0, "total": 0}
            )
            kg_hit = (
                kg_by_key.get(p.display_name.lower())
                or kg_by_key.get(p.person_id.lower())
                or next((kg_by_key[a.lower()] for a in (*p.aliases, *p.messenger_names) if a.lower() in kg_by_key), None)
            )
            item["kg_entity_id"] = kg_hit[0] if kg_hit else None
            item["kg_entity_name"] = kg_hit[1] if kg_hit else None
            out.append(item)
        return out

    def upsert_person(self, profile: PersonProfile) -> None:
        with self._tx() as cur:
            cur.execute(
                """
                INSERT INTO persons (
                    person_id, display_name, voice_access, relation, grammatical_gender,
                    name_forms, address_form, greet_by_name, notify_service,
                    phone_number, phone_numbers, signal_id, whatsapp_ids,
                    messenger_ids, messenger_names, aliases, notes
                ) VALUES (
                    %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s, %s
                )
                ON CONFLICT (person_id) DO UPDATE SET
                    display_name = EXCLUDED.display_name,
                    voice_access = EXCLUDED.voice_access,
                    relation = EXCLUDED.relation,
                    grammatical_gender = EXCLUDED.grammatical_gender,
                    name_forms = EXCLUDED.name_forms,
                    address_form = EXCLUDED.address_form,
                    greet_by_name = EXCLUDED.greet_by_name,
                    notify_service = EXCLUDED.notify_service,
                    phone_number = EXCLUDED.phone_number,
                    phone_numbers = EXCLUDED.phone_numbers,
                    signal_id = EXCLUDED.signal_id,
                    whatsapp_ids = EXCLUDED.whatsapp_ids,
                    messenger_ids = EXCLUDED.messenger_ids,
                    messenger_names = EXCLUDED.messenger_names,
                    aliases = EXCLUDED.aliases,
                    notes = EXCLUDED.notes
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
                    profile.phone_number,
                    list(profile.phone_numbers),
                    profile.signal_id,
                    list(profile.whatsapp_ids),
                    list(profile.messenger_ids),
                    list(profile.messenger_names),
                    list(profile.aliases),
                    profile.notes,
                ),
            )

    def delete_person(self, person_id: str) -> bool:
        from .household import get_household_config  # noqa: PLC0415

        pid = (person_id or "").strip().lower()
        hh = get_household_config()
        if pid in hh.adult_ids:
            raise PermissionError(f"Nie można usunąć głównego domownika ({hh.display_name(pid)})")
        with self._tx() as cur:
            cur.execute("SELECT voice_access FROM persons WHERE person_id = %s", (pid,))
            row = cur.fetchone()
            if row and str(row[0] or "").lower() == "full":
                raise PermissionError(f"Nie można usunąć domownika z pełnym dostępem głosowym ({pid})")
            cur.execute("DELETE FROM persons WHERE person_id = %s", (pid,))
            return cur.rowcount > 0

    def merge_persons(
        self,
        *,
        source_person_id: str,
        target_person_id: str,
        dry_run: bool = False,
        merge_kg: bool = True,
        allow_vaults: bool = True,
    ) -> dict[str, Any]:
        """Manually merge `source_person_id` into `target_person_id` across `persons` and all memory/chat/sentiment tables.

        Invariants:
        - Protected adult household owners (`voice_access='full'`) CANNOT be the deleted source (they may be the target).
        - All phones, WhatsApp IDs, Messenger IDs/names, Signal ID, and aliases (including source's display name)
          are combined losslessly onto the target profile.
        - All historical references (`messages_archive`, `memory_l1`, `memory_l2`, `memory_l3`, `sentiment_records`,
          `sentiment_threads`, and optionally matching `kg_entities`) are rewritten atomically before deleting source.
        """
        from .household import get_household_config  # noqa: PLC0415

        src_id = (source_person_id or "").strip().lower()
        dst_id = (target_person_id or "").strip().lower()
        if not src_id or not dst_id:
            raise ValueError("Wybierz kontakt źródłowy i docelowy do scalenia")
        if src_id == dst_id:
            raise ValueError("Kontakt źródłowy i docelowy muszą być różne")
        hh = get_household_config()
        if src_id in hh.adult_ids:
            raise PermissionError(
                f"Nie można usunąć głównego domownika ({hh.display_name(src_id)}) jako źródła scalania. "
                "Możesz natomiast scalić duplikat DO profilu domownika."
            )

        reg = self.load_persons()
        src = reg.get(src_id)
        dst = reg.get(dst_id)
        if src is None:
            raise ValueError(f"Nie znaleziono kontaktu źródłowego: {src_id!r}")
        if src.voice_access == "full":
            raise PermissionError(f"Nie można usunąć domownika z pełnym dostępem ({src.display_name}) jako źródła scalania.")
        if dst is None:
            raise ValueError(f"Nie znaleziono kontaktu docelowego: {dst_id!r}")

        def _fold_p(val: str) -> str:
            s = (val or "").strip().lower().replace("ł", "l")
            s = "".join(ch for ch in unicodedata.normalize("NFKD", s) if not unicodedata.combining(ch))
            return " ".join(s.split())

        # Combine identifiers losslessly (PersonProfile.__post_init__ deduplicates & normalizes E.164 / IDs)
        merged_phones = tuple(list(dst.phone_numbers) + list(src.phone_numbers))
        merged_primary_phone = dst.phone_number or src.phone_number
        merged_signal = dst.signal_id or src.signal_id or merged_primary_phone
        merged_wa = tuple(list(dst.whatsapp_ids) + list(src.whatsapp_ids))
        merged_fb_ids = tuple(list(dst.messenger_ids) + list(src.messenger_ids))
        merged_fb_names = tuple(list(dst.messenger_names) + list(src.messenger_names))

        extra_aliases = list(dst.aliases) + list(src.aliases)
        if src.display_name and _fold_p(src.display_name) != _fold_p(dst.display_name):
            extra_aliases.append(src.display_name)
        merged_aliases = tuple(extra_aliases)

        merged_notes = dst.notes.strip()
        if src.notes.strip() and src.notes.strip().lower() not in merged_notes.lower():
            merged_notes = f"{merged_notes} | {src.notes.strip()}" if merged_notes else src.notes.strip()
        merged_notes = merged_notes[:500]

        merged_name_forms = dict(dst.name_forms or {})
        if _fold_p(src.display_name.split()[0] if src.display_name else "") == _fold_p(
            dst.display_name.split()[0] if dst.display_name else ""
        ):
            for k, v in (src.name_forms or {}).items():
                if k not in merged_name_forms and v:
                    merged_name_forms[k] = v

        merged_profile = PersonProfile(
            person_id=dst.person_id,
            display_name=dst.display_name,
            voice_access=dst.voice_access,
            relation=dst.relation,
            grammatical_gender=dst.grammatical_gender,
            name_forms=merged_name_forms,
            address_form=dst.address_form,
            greet_by_name=dst.greet_by_name,
            notify_service=dst.notify_service or src.notify_service,
            phone_number=merged_primary_phone,
            phone_numbers=merged_phones,
            signal_id=merged_signal,
            whatsapp_ids=merged_wa,
            messenger_ids=merged_fb_ids,
            messenger_names=merged_fb_names,
            aliases=merged_aliases,
            notes=merged_notes,
        )

        # Look up matching KG person entities (optional merge)
        kg_src_entity: tuple[int, str] | None = None
        kg_dst_entity: tuple[int, str] | None = None
        with self._tx() as cur:
            cur.execute("SELECT COUNT(*) FROM messages_archive WHERE sender_person_id = %s", (src_id,))
            msgs_cnt = int((cur.fetchone() or (0,))[0] or 0)

            cur.execute("SELECT COUNT(*) FROM memory_l1 WHERE LOWER(speaker) = %s", (src_id,))
            l1_cnt = int((cur.fetchone() or (0,))[0] or 0)

            cur.execute(
                """
                SELECT COUNT(*) FROM memory_l2
                WHERE EXISTS (
                    SELECT 1 FROM jsonb_array_elements_text(
                        CASE WHEN jsonb_typeof(participants) = 'array' THEN participants ELSE '[]'::jsonb END
                    ) elem
                    WHERE LOWER(elem) = %s
                )
                """,
                (src_id,),
            )
            l2_cnt = int((cur.fetchone() or (0,))[0] or 0)

            cur.execute(
                """
                SELECT COUNT(*) FROM memory_l3
                WHERE LOWER(owner_id) = %s OR %s = ANY(known_to) OR %s = ANY(hidden_from)
                """,
                (src_id, src_id, src_id),
            )
            l3_cnt = int((cur.fetchone() or (0,))[0] or 0)

            cur.execute(
                "SELECT COUNT(*) FROM sentiment_records WHERE LOWER(COALESCE(speaker_id, '')) = %s",
                (src_id,),
            )
            sent_rec_cnt = int((cur.fetchone() or (0,))[0] or 0)

            cur.execute(
                "SELECT COUNT(*) FROM sentiment_threads WHERE %s = ANY(participant_ids)",
                (src_id,),
            )
            sent_th_cnt = int((cur.fetchone() or (0,))[0] or 0)

            if merge_kg:
                cur.execute(
                    """
                    SELECT entity_id, name FROM kg_entities
                    WHERE kind = 'person' AND (LOWER(name) = LOWER(%s) OR LOWER(%s) = ANY(SELECT LOWER(a) FROM unnest(aliases) a))
                    ORDER BY CASE WHEN LOWER(name) = LOWER(%s) THEN 0 ELSE 1 END, entity_id ASC
                    LIMIT 1
                    """,
                    (src.display_name, src.display_name, src.display_name),
                )
                r_ks = cur.fetchone()
                if r_ks:
                    kg_src_entity = (int(r_ks[0]), str(r_ks[1]))
                cur.execute(
                    """
                    SELECT entity_id, name FROM kg_entities
                    WHERE kind = 'person' AND (LOWER(name) = LOWER(%s) OR LOWER(%s) = ANY(SELECT LOWER(a) FROM unnest(aliases) a))
                    ORDER BY CASE WHEN LOWER(name) = LOWER(%s) THEN 0 ELSE 1 END, entity_id ASC
                    LIMIT 1
                    """,
                    (dst.display_name, dst.display_name, dst.display_name),
                )
                r_kd = cur.fetchone()
                if r_kd:
                    kg_dst_entity = (int(r_kd[0]), str(r_kd[1]))

            if dry_run:
                return {
                    "ok": True,
                    "dry_run": True,
                    "source": src.to_dict(),
                    "target": dst.to_dict(),
                    "merged_preview": merged_profile.to_dict(),
                    "counts": {
                        "messages_archive": msgs_cnt,
                        "memory_l1": l1_cnt,
                        "memory_l2": l2_cnt,
                        "memory_l3": l3_cnt,
                        "sentiment_records": sent_rec_cnt,
                        "sentiment_threads": sent_th_cnt,
                        "kg_merge_pair": (
                            {"source_id": kg_src_entity[0], "source_name": kg_src_entity[1], "target_id": kg_dst_entity[0], "target_name": kg_dst_entity[1]}
                            if (kg_src_entity and kg_dst_entity and kg_src_entity[0] != kg_dst_entity[0])
                            else None
                        ),
                    },
                }

            # --- Execute atomic merge in PostgreSQL ---
            # 1. Upsert merged target profile FIRST so FK references stay valid
            cur.execute(
                """
                UPDATE persons SET
                    notify_service = %s,
                    name_forms = %s::jsonb,
                    phone_number = %s,
                    phone_numbers = %s,
                    signal_id = %s,
                    whatsapp_ids = %s,
                    messenger_ids = %s,
                    messenger_names = %s,
                    aliases = %s,
                    notes = %s
                WHERE person_id = %s
                """,
                (
                    merged_profile.notify_service,
                    json.dumps(merged_profile.name_forms, ensure_ascii=False),
                    merged_profile.phone_number,
                    list(merged_profile.phone_numbers),
                    merged_profile.signal_id,
                    list(merged_profile.whatsapp_ids),
                    list(merged_profile.messenger_ids),
                    list(merged_profile.messenger_names),
                    list(merged_profile.aliases),
                    merged_profile.notes,
                    dst_id,
                ),
            )

            # 2. Repoint messages_archive
            cur.execute(
                """
                UPDATE messages_archive
                SET sender_person_id = %s,
                    sender_name = CASE
                        WHEN LOWER(TRIM(sender_name)) IN (LOWER(%s), LOWER(%s)) THEN %s
                        ELSE sender_name
                    END
                WHERE sender_person_id = %s
                """,
                (dst_id, src.display_name, src_id, dst.display_name, src_id),
            )
            msgs_updated = int(cur.rowcount)

            # 3. Repoint memory_l1 & flag parent L2 for recompress
            cur.execute(
                "UPDATE memory_l1 SET speaker = %s WHERE LOWER(speaker) = %s RETURNING session_id",
                (dst_id, src_id),
            )
            l1_rows = cur.fetchall()
            l1_updated = len(l1_rows)
            l2_recomp = sorted({str(r[0]) for r in l1_rows if r[0]})
            if l2_recomp:
                cur.execute("UPDATE memory_l2 SET needs_recompress = TRUE WHERE session_id = ANY(%s)", (l2_recomp,))

            # 4. Repoint memory_l2 participants JSONB
            cur.execute(
                """
                SELECT session_id, participants FROM memory_l2
                WHERE EXISTS (
                    SELECT 1 FROM jsonb_array_elements_text(
                        CASE WHEN jsonb_typeof(participants) = 'array' THEN participants ELSE '[]'::jsonb END
                    ) elem
                    WHERE LOWER(elem) = %s
                )
                """,
                (src_id,),
            )
            l2_updated = 0
            for sid, parts in cur.fetchall():
                if not isinstance(parts, list):
                    continue
                new_parts: list[str] = []
                for p_item in parts:
                    p_str = str(p_item)
                    rep = dst_id if p_str.strip().lower() == src_id else p_str
                    if rep not in new_parts:
                        new_parts.append(rep)
                cur.execute(
                    "UPDATE memory_l2 SET participants = %s::jsonb WHERE session_id = %s",
                    (json.dumps(new_parts, ensure_ascii=False), sid),
                )
                l2_updated += 1

            # 5. Repoint memory_l3 owner_id / known_to / hidden_from
            cur.execute(
                """
                SELECT fact_id, owner_id, known_to, hidden_from FROM memory_l3
                WHERE LOWER(owner_id) = %s OR %s = ANY(known_to) OR %s = ANY(hidden_from)
                """,
                (src_id, src_id, src_id),
            )
            l3_updated = 0
            for fid, oid, kto, hfr in cur.fetchall():
                new_oid = dst_id if str(oid or "").strip().lower() == src_id else str(oid or "")
                new_kto = list(dict.fromkeys([dst_id if str(x).lower() == src_id else str(x) for x in (kto or [])]))
                new_hfr = list(dict.fromkeys([dst_id if str(x).lower() == src_id else str(x) for x in (hfr or [])]))
                cur.execute(
                    "UPDATE memory_l3 SET owner_id = %s, known_to = %s, hidden_from = %s WHERE fact_id = %s",
                    (new_oid, new_kto, new_hfr, int(fid)),
                )
                l3_updated += 1

            # 6. Repoint sentiment_records & sentiment_threads
            cur.execute(
                """
                UPDATE sentiment_records
                SET speaker_id = %s, speaker_name = %s
                WHERE LOWER(COALESCE(speaker_id, '')) = %s
                """,
                (dst_id, dst.display_name, src_id),
            )
            sent_rec_updated = int(cur.rowcount)

            cur.execute(
                "SELECT thread_id, participant_ids, participants FROM sentiment_threads WHERE %s = ANY(participant_ids)",
                (src_id,),
            )
            sent_th_updated = 0
            for tid, pids, pnames in cur.fetchall():
                new_pids = list(dict.fromkeys([dst_id if str(x).lower() == src_id else str(x) for x in (pids or [])]))
                new_pnames = list(
                    dict.fromkeys(
                        [
                            dst.display_name
                            if _fold_p(str(x)) in (_fold_p(src.display_name), src_id)
                            else str(x)
                            for x in (pnames or [])
                        ]
                    )
                )
                cur.execute(
                    "UPDATE sentiment_threads SET participant_ids = %s, participants = %s WHERE thread_id = %s",
                    (new_pids, new_pnames, int(tid)),
                )
                sent_th_updated += 1

            # 7. Delete obsolete source person
            cur.execute("DELETE FROM persons WHERE person_id = %s", (src_id,))

        # 8. Optional KG person entity merge (outside main TX to reuse admin_kg_merge_entities cleanly)
        kg_merge_res = None
        if merge_kg and kg_src_entity is not None:
            try:
                if kg_dst_entity is not None and kg_src_entity[0] != kg_dst_entity[0]:
                    kg_merge_res = self.admin_kg_merge_entities(
                        source_entity_id=kg_src_entity[0],
                        target_entity_id=kg_dst_entity[0],
                        allow_vaults=allow_vaults,
                    )
                elif kg_dst_entity is None:
                    # Target doesn't have a KG entity yet: upsert target with merged aliases and merge source into it
                    dst_kg = self.upsert_kg_entity(
                        kind="person",
                        name=merged_profile.display_name,
                        aliases=list(dict.fromkeys([*merged_profile.aliases, *merged_profile.messenger_names])),
                        scope="HOUSEHOLD",
                    )
                    if dst_kg and int(dst_kg) != kg_src_entity[0]:
                        kg_merge_res = self.admin_kg_merge_entities(
                            source_entity_id=kg_src_entity[0],
                            target_entity_id=int(dst_kg),
                            allow_vaults=allow_vaults,
                        )
            except Exception as exc:
                log.warning("KG entity merge during person merge %s -> %s skipped: %s", src_id, dst_id, exc)
                kg_merge_res = {"skipped": True, "reason": str(exc)}

        return {
            "ok": True,
            "dry_run": False,
            "source_person_id": src_id,
            "source_display_name": src.display_name,
            "target_person_id": dst_id,
            "target_display_name": dst.display_name,
            "person": merged_profile.to_dict(),
            "updated": {
                "messages_archive": msgs_updated,
                "memory_l1": l1_updated,
                "memory_l2": l2_updated,
                "memory_l3": l3_updated,
                "sentiment_records": sent_rec_updated,
                "sentiment_threads": sent_th_updated,
            },
            "kg_merge": kg_merge_res,
        }

    def load_whatsapp_lid_map(self, *, force_refresh: bool = False) -> dict[str, str]:
        """Return `{lid: pn, 'lid-<lid>': pn}` from `mautrix_whatsapp.whatsmeow_lid_map` (read-only, cached 60s)."""
        now = time.monotonic()
        cached = getattr(self, "_lid_map_cache", None)
        if not force_refresh and cached is not None and (now - float(cached[0])) < 60.0:
            return dict(cached[1])
        out: dict[str, str] = {}
        conn = None
        try:
            conn = self._connect_sibling_db("mautrix_whatsapp")
            with conn.cursor() as cur:
                cur.execute("SELECT lid, pn FROM whatsmeow_lid_map WHERE lid IS NOT NULL AND pn IS NOT NULL")
                for lid, pn in cur.fetchall():
                    l_s = str(lid or "").strip()
                    p_s = str(pn or "").strip()
                    if l_s and p_s:
                        out[l_s] = p_s
                        out[f"lid-{l_s}"] = p_s
        except Exception as exc:
            log.debug("Could not read whatsmeow_lid_map: %s", exc)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
        self._lid_map_cache = (time.monotonic(), dict(out))
        return out

    def discover_bridge_contacts(
        self,
        *,
        query: str = "",
        platform: str = "",
        only_unmapped: bool = False,
        limit: int = 120,
    ) -> list[dict[str, Any]]:
        """Discover real contacts from WhatsApp (`mautrix_whatsapp`), Messenger (`mautrix_meta`),
        and `messages_archive` (Signal/WA/Msg), matched against `persons` for 1-click linking."""
        reg = self.load_persons()
        lid_map = self.load_whatsapp_lid_map()
        plat_set = {
            p.strip().lower()
            for p in (platform or "").split(",")
            if p.strip() and p.strip().lower() != "all"
        }
        q_low = (query or "").strip().lower()

        # Gather message counts by (platform, cleaned sender_name / sender_id) from messages_archive
        msg_counts_by_name: dict[tuple[str, str], int] = {}
        msg_counts_by_sid: dict[tuple[str, str], int] = {}
        archive_senders: list[tuple[str, str, str, int]] = []
        with self._tx() as cur:
            cur.execute(
                """
                SELECT platform, COALESCE(sender_id, ''), sender_name, COUNT(*)
                FROM messages_archive
                GROUP BY platform, COALESCE(sender_id, ''), sender_name
                ORDER BY COUNT(*) DESC
                LIMIT 300
                """
            )
            for pl, sid, sname, cnt in cur.fetchall():
                pl_s = str(pl)
                sid_s = str(sid or "").strip()
                sn_s = str(sname or "").strip()
                n = int(cnt)
                clean_sn = strip_bridge_suffix(sn_s).lower()
                if clean_sn:
                    msg_counts_by_name[(pl_s, clean_sn)] = msg_counts_by_name.get((pl_s, clean_sn), 0) + n
                if sid_s:
                    msg_counts_by_sid[(pl_s, sid_s.lower())] = msg_counts_by_sid.get((pl_s, sid_s.lower()), 0) + n
                archive_senders.append((pl_s, sid_s, sn_s, n))

        contacts: dict[tuple[str, str], dict[str, Any]] = {}
        by_name_key: dict[tuple[str, str], tuple[str, str]] = {}
        by_person_key: dict[tuple[str, str], tuple[str, str]] = {}

        def _is_human_name(val: str) -> bool:
            v = (val or "").strip()
            if not v:
                return False
            if v.lower().startswith("lid-"):
                return False
            if normalize_phone(v):
                return False
            return True

        def _add_contact(pl: str, cid: str, name: str, phone: str, msgs: int, source: str) -> None:
            if plat_set and pl not in plat_set:
                return
            norm_phone = normalize_phone(phone) if phone else ""
            if not norm_phone and cid and pl == "whatsapp":
                lid_pn = lid_map.get(cid) or lid_map.get(cid.removeprefix("lid-")) or ""
                if lid_pn:
                    norm_phone = normalize_phone(lid_pn)
            clean_name = strip_bridge_suffix(name)
            person = reg.resolve_contact(
                platform=pl,
                sender_id=cid,
                sender_name=clean_name,
                phone=norm_phone,
                lid_to_phone=lid_map,
            )
            # Deduplicate: phone-first (collapses WA LID + phone ghost + archive sender into 1 clean row),
            # then fall back to contact_id or already-seen (platform, mapped_person_id) / (platform, display_name).
            key_id = norm_phone or cid.lower() or clean_name.lower()
            if not key_id:
                return
            k: tuple[str, str] | None = (pl, key_id)
            if k not in contacts and person is not None and (pl, person.person_id) in by_person_key:
                k = by_person_key[(pl, person.person_id)]
            elif k not in contacts and not norm_phone and not cid and clean_name and (pl, clean_name.lower()) in by_name_key:
                k = by_name_key[(pl, clean_name.lower())]

            prev = contacts.get(k)
            if prev is not None:
                prev["msg_count"] = max(prev["msg_count"], msgs)
                if not prev["phone"] and norm_phone:
                    prev["phone"] = norm_phone
                if cid and (not prev["contact_id"] or (cid.startswith("lid-") and not prev["contact_id"].startswith("lid-"))):
                    prev["contact_id"] = cid
                if _is_human_name(clean_name) and not _is_human_name(prev["display_name"]):
                    prev["display_name"] = clean_name
                if not prev["mapped_person_id"] and person is not None:
                    prev["mapped_person_id"] = person.person_id
                    prev["mapped_person_name"] = person.display_name
                    by_person_key.setdefault((pl, person.person_id), k)
                if clean_name:
                    by_name_key.setdefault((pl, clean_name.lower()), k)
                return
            contacts[k] = {
                "platform": pl,
                "contact_id": cid,
                "display_name": clean_name or norm_phone or cid,
                "phone": norm_phone,
                "msg_count": msgs,
                "source": source,
                "mapped_person_id": person.person_id if person is not None else None,
                "mapped_person_name": person.display_name if person is not None else None,
            }
            if clean_name:
                by_name_key.setdefault((pl, clean_name.lower()), k)
            if person is not None:
                by_person_key.setdefault((pl, person.person_id), k)

        # 1. WhatsApp ghosts joined with whatsmeow_lid_map (gives real phone numbers!)
        if not plat_set or "whatsapp" in plat_set:
            conn = None
            try:
                conn = self._connect_sibling_db("mautrix_whatsapp")
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT g.id, g.name, lm.pn
                        FROM ghost g
                        LEFT JOIN whatsmeow_lid_map lm ON g.id = 'lid-' || lm.lid OR g.id = lm.lid
                        WHERE COALESCE(g.is_bot, FALSE) = FALSE
                        LIMIT 600
                        """
                    )
                    for gid, gname, pn in cur.fetchall():
                        gid_s = str(gid or "").strip()
                        gn_s = str(gname or "").strip()
                        pn_s = str(pn or "").strip()
                        if not pn_s and gid_s.isdigit() and len(gid_s) >= 9:
                            pn_s = gid_s
                        clean_gn = strip_bridge_suffix(gn_s).lower()
                        mc = max(
                            msg_counts_by_name.get(("whatsapp", clean_gn), 0),
                            msg_counts_by_sid.get(("whatsapp", f"@whatsapp_{gid_s}:alfred.local".lower()), 0),
                        )
                        _add_contact("whatsapp", gid_s, gn_s, pn_s, mc, "mautrix_whatsapp")
            except Exception as exc:
                log.debug("Could not inspect mautrix_whatsapp.ghost: %s", exc)
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass

        # 2. Messenger ghosts from mautrix_meta (gives Facebook numeric IDs & real names!)
        if not plat_set or "messenger" in plat_set:
            conn = None
            try:
                conn = self._connect_sibling_db("mautrix_meta")
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT id, name
                        FROM ghost
                        WHERE COALESCE(is_bot, FALSE) = FALSE
                        LIMIT 600
                        """
                    )
                    for gid, gname in cur.fetchall():
                        gid_s = str(gid or "").strip()
                        gn_s = str(gname or "").strip()
                        clean_gn = strip_bridge_suffix(gn_s).lower()
                        mc = max(
                            msg_counts_by_name.get(("messenger", clean_gn), 0),
                            msg_counts_by_sid.get(("messenger", f"@facebook_{gid_s}:alfred.local".lower()), 0),
                        )
                        _add_contact("messenger", gid_s, gn_s, "", mc, "mautrix_meta")
            except Exception as exc:
                log.debug("Could not inspect mautrix_meta.ghost: %s", exc)
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass

        # 3. Archived message senders (covers Signal + WhatsApp/Messenger exports without ghost entry)
        for pl, sid, sname, cnt in archive_senders:
            clean_sn = strip_bridge_suffix(sname)
            phone_cand = normalize_phone(sid) or normalize_phone(clean_sn)
            cid = normalize_whatsapp_id(sid) if pl == "whatsapp" else (normalize_messenger_id(sid) if pl == "messenger" else sid)
            _add_contact(pl, cid, clean_sn, phone_cand, cnt, "messages_archive")

        rows = list(contacts.values())
        if only_unmapped:
            rows = [r for r in rows if not r["mapped_person_id"]]
        if q_low:
            rows = [
                r
                for r in rows
                if q_low in (r["display_name"] or "").lower()
                or q_low in (r["phone"] or "").lower()
                or q_low in (r["contact_id"] or "").lower()
                or q_low in (r["mapped_person_name"] or "").lower()
            ]
        # Sort: highest message activity first, then unmapped before mapped, then alphabetical
        rows.sort(key=lambda r: (-int(r["msg_count"] or 0), 1 if r["mapped_person_id"] else 0, (r["display_name"] or "").lower()))
        return rows[: max(1, min(int(limit), 300))]

    def link_contact_to_person(
        self,
        *,
        person_id: str,
        platform: str,
        contact_id: str = "",
        contact_name: str = "",
        phone: str = "",
        remap_messages: bool = True,
    ) -> dict[str, Any]:
        """Bind a discovered WhatsApp / Signal / Messenger contact onto an existing person profile."""
        reg = self.load_persons()
        prof = reg.get(person_id)
        if prof is None:
            raise ValueError(f"Nie znaleziono osoby: {person_id!r}")
        pl = (platform or "").strip().lower()
        phones = list(prof.phone_numbers)
        wa_ids = list(prof.whatsapp_ids)
        fb_ids = list(prof.messenger_ids)
        fb_names = list(prof.messenger_names)
        aliases = list(prof.aliases)
        sig_id = prof.signal_id

        norm_ph = normalize_phone(phone)
        if norm_ph:
            phones.append(norm_ph)
            if not sig_id:
                sig_id = norm_ph

        clean_name = strip_bridge_suffix(contact_name)
        if pl == "whatsapp":
            wid = normalize_whatsapp_id(contact_id)
            if wid:
                wa_ids.append(wid)
            if clean_name and not normalize_phone(clean_name) and clean_name.lower() != prof.display_name.lower():
                aliases.append(clean_name)
        elif pl == "messenger":
            fid = normalize_messenger_id(contact_id)
            if fid:
                fb_ids.append(fid)
            if clean_name:
                fb_names.append(clean_name)
        elif pl == "signal":
            if contact_id and not sig_id:
                sig_id = normalize_phone(contact_id) or contact_id.strip()
            if clean_name and not normalize_phone(clean_name) and clean_name.lower() != prof.display_name.lower():
                aliases.append(clean_name)

        updated = PersonProfile(
            person_id=prof.person_id,
            display_name=prof.display_name,
            voice_access=prof.voice_access,
            relation=prof.relation,
            grammatical_gender=prof.grammatical_gender,
            name_forms=dict(prof.name_forms),
            address_form=prof.address_form,
            greet_by_name=prof.greet_by_name,
            notify_service=prof.notify_service,
            phone_number=prof.phone_number or norm_ph or None,
            phone_numbers=tuple(phones),
            signal_id=sig_id,
            whatsapp_ids=tuple(wa_ids),
            messenger_ids=tuple(fb_ids),
            messenger_names=tuple(fb_names),
            aliases=tuple(aliases),
            notes=prof.notes,
        )
        self.upsert_person(updated)
        remap_stats = self.remap_archived_messages_to_persons() if remap_messages else {}
        return {"person": updated.to_dict(), "remap": remap_stats}

    def unlink_contact_from_person(
        self,
        *,
        person_id: str,
        field: str,
        value: str,
    ) -> dict[str, Any]:
        """Remove a single phone / WhatsApp ID / Messenger ID / Messenger name / alias from a person profile."""
        reg = self.load_persons()
        prof = reg.get(person_id)
        if prof is None:
            raise ValueError(f"Nie znaleziono osoby: {person_id!r}")
        fld = (field or "").strip().lower()
        val = (value or "").strip()
        if not val:
            raise ValueError("Wymagana wartość do odpięcia")
        phones = list(prof.phone_numbers)
        prim_phone = prof.phone_number
        sig_id = prof.signal_id
        wa_ids = list(prof.whatsapp_ids)
        fb_ids = list(prof.messenger_ids)
        fb_names = list(prof.messenger_names)
        aliases = list(prof.aliases)

        if fld == "phone":
            norm_v = normalize_phone(val) or val
            phones = [p for p in phones if p != norm_v and p != val]
            if prim_phone in (norm_v, val):
                prim_phone = phones[0] if phones else None
            if sig_id in (norm_v, val):
                sig_id = prim_phone
        elif fld == "whatsapp_id":
            nv = normalize_whatsapp_id(val) or val
            wa_ids = [x for x in wa_ids if x != nv and x != val]
        elif fld == "messenger_id":
            nv = normalize_messenger_id(val) or val
            fb_ids = [x for x in fb_ids if x != nv and x != val]
        elif fld == "messenger_name":
            fb_names = [x for x in fb_names if x.lower() != val.lower()]
        elif fld == "alias":
            aliases = [x for x in aliases if x.lower() != val.lower()]
        else:
            raise ValueError(f"Nieobsługiwane pole do odpięcia: {field!r}")

        updated = PersonProfile(
            person_id=prof.person_id,
            display_name=prof.display_name,
            voice_access=prof.voice_access,
            relation=prof.relation,
            grammatical_gender=prof.grammatical_gender,
            name_forms=dict(prof.name_forms),
            address_form=prof.address_form,
            greet_by_name=prof.greet_by_name,
            notify_service=prof.notify_service,
            phone_number=prim_phone,
            phone_numbers=tuple(phones),
            signal_id=sig_id,
            whatsapp_ids=tuple(wa_ids),
            messenger_ids=tuple(fb_ids),
            messenger_names=tuple(fb_names),
            aliases=tuple(aliases),
            notes=prof.notes,
        )
        self.upsert_person(updated)
        return {"person": updated.to_dict()}

    def remap_archived_messages_to_persons(self, *, normalize_sender_names: bool = True) -> dict[str, Any]:
        """Retroactively map `messages_archive`, `memory_l1`, `memory_l2`, `memory_l3`, `message_digests`, and KG
        to canonical `persons.person_id` & display names (eliminating stale raw phone numbers everywhere)."""
        reg = self.load_persons()
        lid_map = self.load_whatsapp_lid_map()

        # Build ghost display_name -> (contact_id, phone) lookup so older rows without sender_id still map!
        wa_name_lookup: dict[str, tuple[str, str]] = {}
        fb_name_lookup: dict[str, str] = {}
        for dbname in ("mautrix_whatsapp", "mautrix_meta"):
            conn = None
            try:
                conn = self._connect_sibling_db(dbname)
                with conn.cursor() as cur:
                    if dbname == "mautrix_whatsapp":
                        cur.execute(
                            """
                            SELECT g.id, g.name, lm.pn
                            FROM ghost g
                            LEFT JOIN whatsmeow_lid_map lm ON g.id = 'lid-' || lm.lid OR g.id = lm.lid
                            """
                        )
                        for gid, gname, pn in cur.fetchall():
                            k = strip_bridge_suffix(str(gname or "")).lower()
                            if k:
                                wa_name_lookup[k] = (str(gid or ""), str(pn or ""))
                    else:
                        cur.execute("SELECT id, name FROM ghost")
                        for gid, gname in cur.fetchall():
                            k = strip_bridge_suffix(str(gname or "")).lower()
                            if k:
                                fb_name_lookup[k] = str(gid or "")
            except Exception:
                pass
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass

        checked = 0
        mapped = 0
        renamed = 0
        chat_names_cleaned = 0
        l1_updated = 0
        l2_updated = 0
        l3_updated = 0
        digests_updated = 0
        kg_updated = 0
        by_person: dict[str, int] = {}
        with self._tx() as cur:
            # 1. messages_archive: sender_person_id, sender_name, and 1:1 chat_name
            cur.execute(
                """
                SELECT msg_id, platform, COALESCE(sender_id, ''), sender_name, sender_person_id, chat_name, is_group
                FROM messages_archive
                """
            )
            rows = cur.fetchall()
            checked = len(rows)
            for mid, pl, sid, sname, cur_pid, cname, is_grp in rows:
                pl_s = str(pl)
                sid_s = str(sid or "").strip()
                sn_s = str(sname or "").strip()
                cn_s = str(cname or "").strip()
                clean_sn = strip_bridge_suffix(sn_s)
                extra_phone = ""
                eff_sid = sid_s
                if pl_s == "whatsapp" and not eff_sid and clean_sn.lower() in wa_name_lookup:
                    g_id, g_pn = wa_name_lookup[clean_sn.lower()]
                    eff_sid = g_id
                    extra_phone = g_pn
                elif pl_s == "messenger" and not eff_sid and clean_sn.lower() in fb_name_lookup:
                    eff_sid = fb_name_lookup[clean_sn.lower()]

                person = reg.resolve_contact(
                    platform=pl_s,
                    sender_id=eff_sid,
                    sender_name=sn_s,
                    phone=extra_phone,
                    lid_to_phone=lid_map,
                )
                new_pid = person.person_id if person is not None else cur_pid
                new_name = (person.display_name if (person is not None and normalize_sender_names) else sn_s)
                if person is None and normalize_sender_names:
                    new_name = reg.replace_known_phones_in_text(sn_s)

                new_cname = cn_s
                if normalize_sender_names and cn_s:
                    if not bool(is_grp):
                        peer_hit = reg.resolve_contact(platform=pl_s, sender_name=cn_s, lid_to_phone=lid_map)
                        if peer_hit is not None:
                            new_cname = peer_hit.display_name
                        else:
                            new_cname = reg.replace_known_phones_in_text(cn_s)
                    else:
                        new_cname = reg.replace_known_phones_in_text(cn_s)

                need_update = (
                    (new_pid != cur_pid)
                    or (eff_sid and eff_sid != sid_s)
                    or (new_name != sn_s)
                    or (new_cname != cn_s)
                )
                if need_update:
                    cur.execute(
                        """
                        UPDATE messages_archive
                        SET sender_person_id = %s,
                            sender_id = COALESCE(NULLIF(%s, ''), sender_id),
                            sender_name = %s,
                            chat_name = %s
                        WHERE msg_id = %s
                        """,
                        (new_pid, eff_sid, new_name, new_cname, int(mid)),
                    )
                    if new_name != sn_s:
                        renamed += 1
                    if new_cname != cn_s:
                        chat_names_cleaned += 1
                if person is not None:
                    mapped += 1
                    by_person[person.person_id] = by_person.get(person.person_id, 0) + 1

            # 2. memory_l1: speaker normalization if raw phone number was stored
            cur.execute("SELECT utterance_id, speaker FROM memory_l1")
            for uid, sp in cur.fetchall():
                sp_s = str(sp or "")
                new_sp = reg.normalize_participant(sp_s, lid_to_phone=lid_map)
                if new_sp != sp_s:
                    cur.execute("UPDATE memory_l1 SET speaker = %s WHERE utterance_id = %s", (new_sp, int(uid)))
                    l1_updated += 1

            # 3. memory_l2: participants, active_topic, rolling_summary, positions
            cur.execute("SELECT session_id, participants, active_topic, rolling_summary, positions FROM memory_l2")
            for sid_l2, parts_raw, topic_raw, sum_raw, pos_raw in cur.fetchall():
                parts_in = list(parts_raw or [])
                parts_out: list[str] = []
                seen_parts: set[str] = set()
                for p_el in parts_in:
                    norm_p = reg.normalize_participant(str(p_el or ""), lid_to_phone=lid_map)
                    if norm_p and norm_p.lower() not in seen_parts:
                        seen_parts.add(norm_p.lower())
                        parts_out.append(norm_p)
                topic_in = str(topic_raw or "")
                topic_out = reg.replace_known_phones_in_text(topic_in)
                sum_in = str(sum_raw or "")
                sum_out = reg.replace_known_phones_in_json(sum_in)
                pos_in_json = json.dumps(list(pos_raw or []), ensure_ascii=False)
                pos_out_json = reg.replace_known_phones_in_json(pos_in_json)
                if parts_out != parts_in or topic_out != topic_in or sum_out != sum_in or pos_out_json != pos_in_json:
                    cur.execute(
                        """
                        UPDATE memory_l2
                        SET participants = %s::jsonb,
                            active_topic = %s,
                            rolling_summary = %s,
                            positions = %s::jsonb
                        WHERE session_id = %s
                        """,
                        (json.dumps(parts_out, ensure_ascii=False), topic_out, sum_out, pos_out_json, str(sid_l2)),
                    )
                    l2_updated += 1

            # 4. memory_l3: content and source
            cur.execute("SELECT fact_id, content, source FROM memory_l3")
            for fid, cont_raw, src_raw in cur.fetchall():
                cont_in, src_in = str(cont_raw or ""), str(src_raw or "")
                cont_out = reg.replace_known_phones_in_text(cont_in)
                src_out = reg.replace_known_phones_in_text(src_in)
                if cont_out != cont_in or src_out != src_in:
                    cur.execute(
                        "UPDATE memory_l3 SET content = %s, source = %s WHERE fact_id = %s",
                        (cont_out, src_out, int(fid)),
                    )
                    l3_updated += 1

            # 5. message_digests: chat_name and summary
            cur.execute("SELECT digest_id, chat_name, summary FROM message_digests")
            for did, d_cn, d_sum in cur.fetchall():
                cn_in, sum_in = str(d_cn or ""), str(d_sum or "")
                cn_out = reg.replace_known_phones_in_text(cn_in)
                sum_out = reg.replace_known_phones_in_text(sum_in)
                if cn_out != cn_in or sum_out != sum_in:
                    cur.execute(
                        "UPDATE message_digests SET chat_name = %s, summary = %s WHERE digest_id = %s",
                        (cn_out, sum_out, int(did)),
                    )
                    digests_updated += 1

            # 6. kg_entities & kg_relations: replace raw phone node/endpoint names safely
            cur.execute("SELECT entity_id, kind, name FROM kg_entities")
            for eid, ekind, ename in cur.fetchall():
                en_in = str(ename or "")
                en_out = reg.replace_known_phones_in_text(en_in)
                if en_out != en_in and en_out:
                    cur.execute(
                        "SELECT entity_id FROM kg_entities WHERE kind = %s AND name = %s AND entity_id <> %s LIMIT 1",
                        (ekind, en_out, int(eid)),
                    )
                    if cur.fetchone() is None:
                        cur.execute("UPDATE kg_entities SET name = %s, updated_at = NOW() WHERE entity_id = %s", (en_out, int(eid)))
                        kg_updated += 1
            cur.execute("SELECT relation_id, subject_name, predicate, object_name FROM kg_relations")
            for rid, rsub, rpred, robj in cur.fetchall():
                sub_in, obj_in = str(rsub or ""), str(robj or "")
                sub_out = reg.replace_known_phones_in_text(sub_in)
                obj_out = reg.replace_known_phones_in_text(obj_in)
                if sub_out != sub_in or obj_out != obj_in:
                    cur.execute(
                        "SELECT relation_id FROM kg_relations WHERE subject_name = %s AND predicate = %s AND object_name = %s AND relation_id <> %s LIMIT 1",
                        (sub_out, rpred, obj_out, int(rid)),
                    )
                    if cur.fetchone() is None:
                        cur.execute(
                            "UPDATE kg_relations SET subject_name = %s, object_name = %s WHERE relation_id = %s",
                            (sub_out, obj_out, int(rid)),
                        )
                        kg_updated += 1

        return {
            "checked": checked,
            "mapped": mapped,
            "display_names_cleaned": renamed,
            "chat_names_cleaned": chat_names_cleaned,
            "l1_updated": l1_updated,
            "l2_updated": l2_updated,
            "l3_updated": l3_updated,
            "digests_updated": digests_updated,
            "kg_updated": kg_updated,
            "by_person": by_person,
        }

    def log_egress(self, rec: EgressRecord) -> None:
        """EgressGuard log_sink: persists metadata-only egress records (no payload content)."""
        with self._tx() as cur:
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
        with self._tx() as cur:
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
        with self._tx() as cur:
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
        text_fast: str | None = None,
        replace_on_conflict: bool = False,
    ) -> int:
        eff_fast = text_fast if text_fast is not None else text
        with self._tx() as cur:
            if external_utterance_id:
                if replace_on_conflict:
                    cur.execute(
                        """
                        INSERT INTO memory_l1 (
                            zone, speaker, text, text_fast, session_id, external_utterance_id,
                            stt_model_fast, confidence, priority, node_id, audio_duration_ms
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (external_utterance_id) WHERE external_utterance_id IS NOT NULL
                        DO UPDATE SET
                            text = EXCLUDED.text,
                            text_fast = EXCLUDED.text_fast,
                            audio_duration_ms = COALESCE(EXCLUDED.audio_duration_ms, memory_l1.audio_duration_ms),
                            confidence = COALESCE(EXCLUDED.confidence, memory_l1.confidence)
                        RETURNING utterance_id, session_id
                        """,
                        (
                            zone,
                            speaker,
                            text,
                            eff_fast,
                            session_id,
                            external_utterance_id,
                            stt_model_fast,
                            confidence,
                            priority,
                            node_id,
                            audio_duration_ms,
                        ),
                    )
                    row = cur.fetchone()
                    utt_id = int(row[0])
                    linked_sid = row[1]
                    if linked_sid:
                        cur.execute(
                            "UPDATE memory_l2 SET needs_recompress = TRUE WHERE session_id = %s",
                            (linked_sid,),
                        )
                    return utt_id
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
                        eff_fast,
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
        """Apply accurate 2nd-pass STT text to an archived L1 utterance (updates search_tsv & flags L2 recompress)."""
        with self._tx() as cur:
            cur.execute(
                """
                UPDATE memory_l1
                SET text = %s,
                    text_refined = %s,
                    stt_model_refined = %s,
                    confidence = COALESCE(%s, confidence)
                WHERE external_utterance_id = %s
                RETURNING session_id
                """,
                (text_refined, text_refined, stt_model_refined, confidence, external_utterance_id),
            )
            row = cur.fetchone()
            if not row:
                return False
            sid = row[0]
            if sid:
                cur.execute(
                    "UPDATE memory_l2 SET needs_recompress = TRUE WHERE session_id = %s",
                    (sid,),
                )
            return True

    def link_l1_to_l2_session(
        self,
        session_id: str,
        *,
        utterance_ids: Sequence[int] = (),
        external_utterance_ids: Sequence[str] = (),
    ) -> int:
        """Link archived memory_l1 rows to the memory_l2 session_id that compressed them."""
        uids = [int(x) for x in utterance_ids if x is not None]
        ext_ids = [str(x) for x in external_utterance_ids if x]
        if not uids and not ext_ids:
            return 0
        updated = 0
        with self._tx() as cur:
            if uids:
                cur.execute(
                    "UPDATE memory_l1 SET session_id = %s WHERE utterance_id = ANY(%s)",
                    (session_id, uids),
                )
                updated += int(cur.rowcount)
            if ext_ids:
                cur.execute(
                    "UPDATE memory_l1 SET session_id = %s WHERE external_utterance_id = ANY(%s)",
                    (session_id, ext_ids),
                )
                updated += int(cur.rowcount)
        return updated

    @staticmethod
    def _coerce_iso_date(val: Any) -> str | None:
        if val is None or val == "":
            return None
        if isinstance(val, dt.datetime):
            return val.date().isoformat()
        if isinstance(val, dt.date):
            return val.isoformat()
        s = str(val).strip()[:10]
        if not s:
            return None
        return dt.date.fromisoformat(s).isoformat()

    def _append_date_window_clauses(
        self,
        clauses: list[str],
        params: list[Any],
        col_sql: str,
        *,
        days: int | None = None,
        hours: int | None = None,
        date_from: dt.date | dt.datetime | str | None = None,
        date_to: dt.date | dt.datetime | str | None = None,
        all_time: bool = False,
    ) -> bool:
        """Append date-window SQL filters on `col_sql`. Returns True if an explicit date_from/date_to was applied."""
        d_from = self._coerce_iso_date(date_from)
        d_to = self._coerce_iso_date(date_to)
        if d_from or d_to:
            if d_from:
                clauses.append(f"{col_sql} >= %s::date")
                params.append(d_from)
            if d_to:
                clauses.append(f"{col_sql} < (%s::date + INTERVAL '1 day')")
                params.append(d_to)
            return True
        if all_time:
            return False
        if hours is not None:
            clauses.append(f"{col_sql} >= NOW() - (%s * INTERVAL '1 hour')")
            params.append(max(1, int(hours)))
        elif days is not None and int(days) > 0:
            clauses.append(f"{col_sql} >= NOW() - (%s * INTERVAL '1 day')")
            params.append(int(days))
        return False

    def fetch_uncompressed_l1_batches(
        self,
        *,
        max_batches: int = 12,
        max_utts_per_batch: int = 30,
        zone: str | None = None,
        gap_minutes: int = 30,
        date_from: dt.date | dt.datetime | str | None = None,
        date_to: dt.date | dt.datetime | str | None = None,
        days: int | None = None,
    ) -> list[dict[str, Any]]:
        """Group memory_l1 utterances without an L2 session (`session_id IS NULL`) into per-zone time batches."""
        clauses = ["session_id IS NULL"]
        params: list[Any] = []
        if zone:
            clauses.append("zone = %s")
            params.append(zone)
        self._append_date_window_clauses(
            clauses,
            params,
            "ts",
            days=days,
            date_from=date_from,
            date_to=date_to,
        )
        row_limit = max(100, int(max_batches) * int(max_utts_per_batch) * 2)
        params.append(row_limit)
        with self._tx() as cur:
            cur.execute(
                f"""
                SELECT utterance_id, zone, speaker, COALESCE(text_refined, text) AS eff_text, ts, external_utterance_id
                FROM memory_l1
                WHERE {' AND '.join(clauses)}
                ORDER BY zone ASC, ts ASC, utterance_id ASC
                LIMIT %s
                """,
                tuple(params),
            )
            rows = cur.fetchall()

        batches: list[dict[str, Any]] = []
        cur_batch: dict[str, Any] | None = None
        last_ts: dt.datetime | None = None
        gap_delta = dt.timedelta(minutes=max(1, int(gap_minutes)))

        for r in rows:
            utt = {
                "utterance_id": int(r[0]),
                "zone": str(r[1]),
                "speaker": str(r[2] or "domownik"),
                "text": str(r[3] or ""),
                "ts": r[4],
                "external_utterance_id": r[5],
            }
            need_new = (
                cur_batch is None
                or cur_batch["zone"] != utt["zone"]
                or len(cur_batch["utterances"]) >= max_utts_per_batch
                or (last_ts is not None and utt["ts"] is not None and (utt["ts"] - last_ts) > gap_delta)
            )
            if need_new:
                if len(batches) >= max_batches:
                    break
                cur_batch = {"zone": utt["zone"], "utterances": []}
                batches.append(cur_batch)
            cur_batch["utterances"].append(utt)
            last_ts = utt["ts"]
        return batches

    def fetch_l2_needing_recompress(
        self,
        *,
        limit: int = 8,
        date_from: dt.date | dt.datetime | str | None = None,
        date_to: dt.date | dt.datetime | str | None = None,
        days: int | None = None,
    ) -> list[dict[str, Any]]:
        """Return L2 sessions flagged `needs_recompress = TRUE` (e.g. after 2nd-pass Whisper refinement) with their L1 lines."""
        clauses = ["needs_recompress = TRUE"]
        params: list[Any] = []
        self._append_date_window_clauses(
            clauses,
            params,
            "updated_at",
            days=days,
            date_from=date_from,
            date_to=date_to,
        )
        params.append(max(1, int(limit)))
        with self._tx() as cur:
            cur.execute(
                f"""
                SELECT session_id, zone, participants, active_topic
                FROM memory_l2
                WHERE {' AND '.join(clauses)}
                ORDER BY updated_at ASC
                LIMIT %s
                """,
                tuple(params),
            )
            sess_rows = cur.fetchall()
            out: list[dict[str, Any]] = []
            for s in sess_rows:
                sid = str(s[0])
                cur.execute(
                    """
                    SELECT utterance_id, speaker, COALESCE(text_refined, text) AS eff_text, ts
                    FROM memory_l1
                    WHERE session_id = %s
                    ORDER BY ts ASC, utterance_id ASC
                    LIMIT 120
                    """,
                    (sid,),
                )
                utts = [
                    {"utterance_id": int(u[0]), "speaker": str(u[1] or "domownik"), "text": str(u[2] or ""), "ts": u[3]}
                    for u in cur.fetchall()
                ]
                out.append(
                    {
                        "session_id": sid,
                        "zone": str(s[1]),
                        "participants": list(s[2] or []),
                        "topic": str(s[3] or ""),
                        "utterances": utts,
                    }
                )
            return out

    def clear_l2_recompress_flag(self, session_id: str) -> None:
        with self._tx() as cur:
            cur.execute("UPDATE memory_l2 SET needs_recompress = FALSE WHERE session_id = %s", (str(session_id),))

    def delete_recent_l1(self, *, zone: str, seconds: int = 60) -> int:
        """Delete recent L1 rows from PostgreSQL (used by F16 'zapomnij' and REMOTE_AUDIENCE ~60s scrub)."""
        with self._tx() as cur:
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
        exclude_stale: bool = True,
        query_embedding: list[float] | None = None,
        max_vector_distance: float | None = None,
    ) -> list[L3Fact]:
        """Hybrid search over memory_l3: Reciprocal Rank Fusion of GIN FTS + pgvector cosine similarity."""
        q = (query or "").strip()
        if not q and not query_embedding:
            return []
        conf_clause = "" if include_unconfirmed else "AND f.confirmed = TRUE"
        stale_clause = (
            "AND NOT (f.flags && ARRAY['outdated', 'contradicted', 'duplicate', 'expired']::text[]) "
            "AND (f.expires_at IS NULL OR f.expires_at > NOW())"
            if exclude_stale
            else ""
        )
        rrf_k = 60.0
        scores: dict[int, float] = {}
        facts_by_id: dict[int, L3Fact] = {}

        select_cols = """
            f.fact_id, f.scope, f.content, f.owner_id, f.category, f.flags, f.known_to, f.hidden_from,
            COALESCE(
                f.fact_date,
                f.source_occurred_at::date,
                (SELECT MAX(l2.updated_at)::date
                 FROM memory_l3_sources s
                 JOIN memory_l2 l2 ON l2.session_id = s.l2_session_id
                 WHERE s.fact_id = f.fact_id),
                f.created_at::date
            ) AS source_date
        """

        def _row_to_fact(r: tuple[Any, ...]) -> L3Fact:
            src_dt = r[8] if len(r) > 8 else None
            return L3Fact(
                fact_id=int(r[0]),
                scope=r[1],
                content=r[2],
                owner_id=r[3],
                category=r[4],
                flags=frozenset(r[5] or ()),
                known_to=frozenset(r[6] or ()),
                hidden_from=frozenset(r[7] or ()),
                source_date=src_dt.isoformat() if hasattr(src_dt, "isoformat") else (str(src_dt) if src_dt else None),
            )

        with self._tx() as cur:
            # 1. Full-text search (GIN search_tsv + word-start Polish stem fallback over non-stopwords)
            fts_rows: list[tuple[Any, ...]] = []
            if q:
                tokens = _extract_search_tokens(q)
                fts_q = " ".join(tokens) if tokens else q
                cur.execute(
                    f"""
                    SELECT {select_cols}
                    FROM memory_l3 f
                    WHERE f.search_tsv @@ plainto_tsquery('simple', %s)
                      {conf_clause}
                      {stale_clause}
                    ORDER BY ts_rank(f.search_tsv, plainto_tsquery('simple', %s)) DESC, f.created_at DESC
                    LIMIT %s
                    """,
                    (fts_q, fts_q, int(limit) * 2),
                )
                fts_rows = cur.fetchall()
                if not fts_rows and tokens:
                    stem = _polish_word_stem(tokens[0])
                    if len(tokens[0]) >= 5 or len(tokens) == 1:
                        cur.execute(
                            f"""
                            SELECT {select_cols}
                            FROM memory_l3 f
                            WHERE f.content ~* %s
                              {conf_clause}
                              {stale_clause}
                            ORDER BY f.created_at DESC
                            LIMIT %s
                            """,
                            (rf"\m{stem}", int(limit) * 2),
                        )
                        fts_rows = cur.fetchall()

            for rank, r in enumerate(fts_rows, start=1):
                fact = _row_to_fact(r)
                facts_by_id[fact.fact_id] = fact
                scores[fact.fact_id] = scores.get(fact.fact_id, 0.0) + 1.0 / (rrf_k + rank)

            # 2. Vector semantic search (pgvector HNSW cosine distance)
            if query_embedding:
                vec_lit = format_pgvector(query_embedding)
                if max_vector_distance is not None:
                    cur.execute(
                        f"""
                        SELECT {select_cols}
                        FROM memory_l3 f
                        WHERE f.embedding IS NOT NULL
                          AND (f.embedding <=> %s::vector) <= %s
                          {conf_clause}
                          {stale_clause}
                        ORDER BY f.embedding <=> %s::vector ASC
                        LIMIT %s
                        """,
                        (vec_lit, float(max_vector_distance), vec_lit, int(limit) * 2),
                    )
                else:
                    cur.execute(
                        f"""
                        SELECT {select_cols}
                        FROM memory_l3 f
                        WHERE f.embedding IS NOT NULL
                          {conf_clause}
                          {stale_clause}
                        ORDER BY f.embedding <=> %s::vector ASC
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
        with self._tx() as cur:
            cur.execute(
                "UPDATE memory_l3 SET embedding = %s::vector WHERE fact_id = %s",
                (format_pgvector(embedding), int(fact_id)),
            )

    # --- Knowledge Graph, Dreaming Jobs & Nightly Router Training Queue ---

    def recent_l2_summaries(
        self,
        *,
        days: int | None = 1,
        hours: int | None = None,
        date_from: dt.date | dt.datetime | str | None = None,
        date_to: dt.date | dt.datetime | str | None = None,
        all_time: bool = False,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        eff_all = bool(all_time) or (hours is None and not date_from and not date_to and (days is None or int(days) <= 0))
        self._append_date_window_clauses(
            clauses,
            params,
            "updated_at",
            days=days,
            hours=hours,
            date_from=date_from,
            date_to=date_to,
            all_time=eff_all,
        )
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, int(limit)))
        with self._tx() as cur:
            cur.execute(
                f"""
                SELECT session_id, zone, active_topic, rolling_summary, updated_at, scope
                FROM (
                    SELECT session_id, zone, active_topic, rolling_summary, updated_at, scope
                    FROM memory_l2
                    {where_sql}
                    ORDER BY updated_at DESC
                    LIMIT %s
                ) sub
                ORDER BY updated_at ASC
                """,
                tuple(params),
            )
            return [
                {
                    "session_id": r[0],
                    "zone": r[1],
                    "topic": r[2],
                    "summary": format_l2_rolling_summary(r[3]),
                    "updated_at": r[4].isoformat() if r[4] else "",
                    "scope": str(r[5] or "HOUSEHOLD"),
                }
                for r in cur.fetchall()
            ]

    def fetch_l2_for_consolidation(
        self,
        *,
        days: int | None = 1,
        hours: int | None = None,
        date_from: dt.date | dt.datetime | str | None = None,
        date_to: dt.date | dt.datetime | str | None = None,
        all_time: bool = False,
        strict_date_window: bool = False,
        limit: int = 100,
        only_pending: bool = True,
        deep: bool = False,
    ) -> list[dict[str, Any]]:
        """Fetch L2 threads eligible for L2->L3 consolidation (incremental by default via watermark columns)."""
        clauses: list[str] = []
        params: list[Any] = []
        d_from = self._coerce_iso_date(date_from)
        d_to = self._coerce_iso_date(date_to)
        eff_all = bool(all_time) or (hours is None and not d_from and not d_to and (days is None or int(days) <= 0))
        if d_from or d_to:
            self._append_date_window_clauses(clauses, params, "updated_at", date_from=d_from, date_to=d_to)
            if only_pending:
                col = "deep_consolidated_at" if deep else "consolidated_at"
                clauses.append(f"({col} IS NULL OR updated_at > {col})")
        elif eff_all:
            if only_pending:
                col = "deep_consolidated_at" if deep else "consolidated_at"
                clauses.append(f"({col} IS NULL OR updated_at > {col})")
            else:
                clauses.append("TRUE")
        elif only_pending and not deep and not strict_date_window:
            # Automatic hourly/nightly cron: never-consolidated threads (e.g. freshly backfilled
            # historical chats whose `updated_at` reflects past date) remain eligible.
            if hours is not None:
                clauses.append(
                    "(consolidated_at IS NULL OR (updated_at > consolidated_at AND updated_at >= NOW() - (%s * INTERVAL '1 hour')))"
                )
                params.append(int(hours))
            else:
                clauses.append(
                    "(consolidated_at IS NULL OR (updated_at > consolidated_at AND updated_at >= NOW() - (%s * INTERVAL '1 day')))"
                )
                params.append(int(days or 1))
        else:
            self._append_date_window_clauses(clauses, params, "updated_at", days=days, hours=hours)
            if only_pending:
                col = "deep_consolidated_at" if deep else "consolidated_at"
                clauses.append(f"({col} IS NULL OR updated_at > {col})")
        if not clauses:
            clauses.append("TRUE")
        params.append(max(1, int(limit)))
        with self._tx() as cur:
            cur.execute(
                f"""
                SELECT session_id, zone, active_topic, rolling_summary, updated_at, consolidated_at, deep_consolidated_at, scope
                FROM (
                    SELECT session_id, zone, active_topic, rolling_summary, updated_at, consolidated_at, deep_consolidated_at, scope
                    FROM memory_l2
                    WHERE {' AND '.join(clauses)}
                    ORDER BY updated_at DESC
                    LIMIT %s
                ) sub
                ORDER BY updated_at ASC
                """,
                tuple(params),
            )
            return [
                {
                    "session_id": str(r[0]),
                    "zone": str(r[1]),
                    "topic": str(r[2] or ""),
                    "summary": format_l2_rolling_summary(r[3]),
                    "updated_at": r[4].isoformat() if r[4] else "",
                    "consolidated_at": r[5].isoformat() if r[5] else None,
                    "deep_consolidated_at": r[6].isoformat() if r[6] else None,
                    "scope": str(r[7] or "HOUSEHOLD"),
                }
                for r in cur.fetchall()
            ]

    def mark_l2_consolidated(self, session_ids: Sequence[str], *, deep: bool = False) -> int:
        sids = [str(s) for s in session_ids if s]
        if not sids:
            return 0
        with self._tx() as cur:
            if deep:
                cur.execute(
                    """
                    UPDATE memory_l2
                    SET deep_consolidated_at = NOW(),
                        consolidated_at = COALESCE(consolidated_at, NOW())
                    WHERE session_id = ANY(%s)
                    """,
                    (sids,),
                )
            else:
                cur.execute(
                    "UPDATE memory_l2 SET consolidated_at = NOW() WHERE session_id = ANY(%s)",
                    (sids,),
                )
            return int(cur.rowcount)

    def link_l3_to_l2_sources(
        self,
        fact_id: int,
        l2_session_ids: Sequence[str],
        *,
        relation_type: str = "extracted",
    ) -> int:
        """Record M:N provenance between a memory_l3 fact and its source memory_l2 session(s).

        When a new L2 thread corroborates an existing L3 fact (`relation_type='corroborated'`),
        automatically boosts `memory_l3.confidence` (capped at 1.0).
        """
        rel = relation_type if relation_type in ("extracted", "corroborated", "updated") else "extracted"
        sids = list(dict.fromkeys(str(s) for s in l2_session_ids if s))
        if not fact_id or not sids:
            return 0
        inserted = 0
        with self._tx() as cur:
            for sid in sids:
                cur.execute(
                    """
                    INSERT INTO memory_l3_sources (fact_id, l2_session_id, relation_type)
                    SELECT %s, m.session_id, %s
                    FROM memory_l2 m
                    WHERE m.session_id = %s
                    ON CONFLICT (fact_id, l2_session_id, relation_type) DO NOTHING
                    """,
                    (int(fact_id), rel, sid),
                )
                inserted += int(cur.rowcount)
            if rel == "corroborated" and inserted > 0:
                cur.execute(
                    "UPDATE memory_l3 SET confidence = LEAST(1.0, confidence + %s) WHERE fact_id = %s",
                    (0.05 * inserted, int(fact_id)),
                )
        return inserted

    def dreaming_queue_summary(self, *, include_vaults: bool = False) -> dict[str, Any]:
        """Live counts of pending L1->L2, L2->L3, and Weekly 90d dreaming work + recent kb_jobs."""
        l2_scope_where = "TRUE" if include_vaults else "scope NOT LIKE 'PRIVATE:%%'"
        l3_scope_where = "TRUE" if include_vaults else "f.scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(f.flags))"
        with self._tx() as cur:
            cur.execute("SELECT COUNT(*) FROM memory_l1 WHERE session_id IS NULL")
            l1_unlinked = int(cur.fetchone()[0])
            cur.execute("SELECT COUNT(*) FROM memory_l1 WHERE session_id IS NOT NULL")
            l1_linked = int(cur.fetchone()[0])
            cur.execute("SELECT COUNT(*) FROM messages_archive WHERE compressed_to_l2 = FALSE")
            chats_uncompressed = int(cur.fetchone()[0])
            cur.execute(f"SELECT COUNT(*) FROM memory_l2 WHERE needs_recompress = TRUE AND {l2_scope_where}")
            l2_recompress = int(cur.fetchone()[0])
            cur.execute(
                f"SELECT COUNT(*) FROM memory_l2 WHERE (consolidated_at IS NULL OR updated_at > consolidated_at) AND {l2_scope_where}"
            )
            l2_pending_l3 = int(cur.fetchone()[0])
            cur.execute(
                f"""
                SELECT COUNT(*),
                       COUNT(*) FILTER (WHERE deep_consolidated_at IS NULL OR updated_at > deep_consolidated_at)
                FROM memory_l2
                WHERE updated_at >= NOW() - INTERVAL '90 days' AND {l2_scope_where}
                """
            )
            l2_total_90d, l2_pending_weekly = cur.fetchone()
            cur.execute(
                f"""
                SELECT COUNT(*)
                FROM memory_l3_sources s
                JOIN memory_l3 f ON f.fact_id = s.fact_id
                WHERE {l3_scope_where}
                """
            )
            l3_links = int(cur.fetchone()[0])
            cur.execute(
                """
                SELECT job_id, kind, started_at, finished_at, lookback_days, status, stats
                FROM kb_jobs
                ORDER BY started_at DESC
                LIMIT 8
                """
            )
            jobs = [
                {
                    "job_id": int(r[0]),
                    "kind": r[1],
                    "started_at": r[2].isoformat() if r[2] else None,
                    "finished_at": r[3].isoformat() if r[3] else None,
                    "lookback_days": int(r[4] or 0),
                    "status": r[5],
                    "stats": r[6] or {},
                }
                for r in cur.fetchall()
            ]
        return {
            "l1_uncompressed_voice": l1_unlinked,
            "l1_linked_to_l2": l1_linked,
            "l1_uncompressed_chats": chats_uncompressed,
            "l2_needs_recompress": l2_recompress,
            "l2_pending_l3": l2_pending_l3,
            "l2_pending_weekly_90d": int(l2_pending_weekly or 0),
            "l2_total_90d": int(l2_total_90d or 0),
            "l3_linked_sources": l3_links,
            "recent_jobs": jobs,
        }

    def recent_l3_facts(self, *, days: int | None = 90, all_time: bool = False, limit: int = 200) -> list[L3Fact]:
        eff_all = bool(all_time) or (days is None or int(days) <= 0)
        with self._tx() as cur:
            if eff_all:
                cur.execute(
                    """
                    SELECT f.fact_id, f.scope, f.content, f.owner_id, f.category, f.flags, f.known_to, f.hidden_from,
                           COALESCE(
                               f.fact_date,
                               f.source_occurred_at::date,
                               (SELECT MAX(l2.updated_at)::date
                                FROM memory_l3_sources s
                                JOIN memory_l2 l2 ON l2.session_id = s.l2_session_id
                                WHERE s.fact_id = f.fact_id),
                               f.created_at::date
                           ) AS source_date
                    FROM memory_l3 f
                    ORDER BY COALESCE(f.fact_date, f.source_occurred_at::date, f.created_at::date) DESC, f.created_at DESC
                    LIMIT %s
                    """,
                    (max(1, int(limit)),),
                )
            else:
                cur.execute(
                    """
                    SELECT f.fact_id, f.scope, f.content, f.owner_id, f.category, f.flags, f.known_to, f.hidden_from,
                           COALESCE(
                               f.fact_date,
                               f.source_occurred_at::date,
                               (SELECT MAX(l2.updated_at)::date
                                FROM memory_l3_sources s
                                JOIN memory_l2 l2 ON l2.session_id = s.l2_session_id
                                WHERE s.fact_id = f.fact_id),
                               f.created_at::date
                           ) AS source_date
                    FROM memory_l3 f
                    WHERE f.created_at >= NOW() - (%s * INTERVAL '1 day')
                       OR f.fact_date >= (NOW() - (%s * INTERVAL '1 day'))::date
                    ORDER BY COALESCE(f.fact_date, f.source_occurred_at::date, f.created_at::date) DESC, f.created_at DESC
                    LIMIT %s
                    """,
                    (int(days), int(days), max(1, int(limit))),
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
                    source_date=r[8].isoformat() if hasattr(r[8], "isoformat") else (str(r[8]) if r[8] else None),
                )
                for r in cur.fetchall()
            ]

    def list_kg_entities(self, *, limit: int = 200) -> list[dict[str, Any]]:
        with self._tx() as cur:
            cur.execute(
                "SELECT kind, name, aliases FROM kg_entities ORDER BY entity_id ASC LIMIT %s",
                (int(limit),),
            )
            return [{"kind": r[0], "name": r[1], "aliases": list(r[2] or [])} for r in cur.fetchall()]

    def flag_l3_fact(self, fact_id: int, flag: str) -> bool:
        """Mark an existing L3 fact with a lifecycle flag (outdated/contradicted/duplicate) without deleting."""
        with self._tx() as cur:
            cur.execute(
                """
                UPDATE memory_l3
                SET flags = CASE
                    WHEN %s = ANY(flags) THEN flags
                    ELSE array_append(flags, %s)
                END
                WHERE fact_id = %s
                """,
                (flag, flag, int(fact_id)),
            )
            return cur.rowcount > 0

    def ensure_kg_links_schema(self) -> None:
        """Idempotently ensure `kg_entity_links` and T4 archive indexes exist on live databases."""
        with self._tx() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS kg_entity_links (
                    entity_id BIGINT NOT NULL REFERENCES kg_entities(entity_id) ON DELETE CASCADE,
                    target_type TEXT NOT NULL CHECK (target_type IN ('l3', 'l2')),
                    target_id TEXT NOT NULL,
                    scope TEXT NOT NULL DEFAULT 'HOUSEHOLD'
                        CHECK (scope = 'HOUSEHOLD' OR scope ~ '^PRIVATE:[a-z0-9_]+$'),
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    PRIMARY KEY (entity_id, target_type, target_id)
                );
                CREATE INDEX IF NOT EXISTS idx_kg_entity_links_target ON kg_entity_links (target_type, target_id);
                CREATE INDEX IF NOT EXISTS idx_kg_entity_links_scope ON kg_entity_links (scope, entity_id);
                CREATE TABLE IF NOT EXISTS kg_duplicate_ignores (
                    entity_a_id BIGINT NOT NULL REFERENCES kg_entities(entity_id) ON DELETE CASCADE,
                    entity_b_id BIGINT NOT NULL REFERENCES kg_entities(entity_id) ON DELETE CASCADE,
                    reason TEXT NOT NULL DEFAULT '',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    PRIMARY KEY (entity_a_id, entity_b_id),
                    CHECK (entity_a_id < entity_b_id)
                );
                CREATE TABLE IF NOT EXISTS ignored_chats (
                    platform TEXT NOT NULL CHECK (platform IN ('signal', 'whatsapp', 'messenger')),
                    chat_id TEXT NOT NULL,
                    canonical_chat_id TEXT,
                    room_id TEXT,
                    chat_name TEXT NOT NULL DEFAULT '',
                    is_group BOOLEAN NOT NULL DEFAULT FALSE,
                    owner_user_id TEXT NOT NULL DEFAULT '',
                    reason TEXT NOT NULL DEFAULT '',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    PRIMARY KEY (platform, chat_id)
                );
                CREATE INDEX IF NOT EXISTS idx_ignored_chats_canon
                    ON ignored_chats (platform, canonical_chat_id) WHERE canonical_chat_id IS NOT NULL;
                CREATE INDEX IF NOT EXISTS idx_ignored_chats_room
                    ON ignored_chats (platform, room_id) WHERE room_id IS NOT NULL;
                CREATE INDEX IF NOT EXISTS idx_messages_archive_l2_session
                    ON messages_archive (l2_session_id, sent_at DESC) WHERE l2_session_id IS NOT NULL;
                DO $$
                BEGIN
                    IF EXISTS (
                        SELECT 1 FROM pg_constraint
                        WHERE conname = 'messages_archive_kind_check'
                          AND conrelid = 'messages_archive'::regclass
                          AND pg_get_constraintdef(oid) NOT LIKE '%video%'
                    ) THEN
                        ALTER TABLE messages_archive DROP CONSTRAINT messages_archive_kind_check;
                        ALTER TABLE messages_archive ADD CONSTRAINT messages_archive_kind_check
                            CHECK (kind IN ('text', 'voice', 'image', 'video', 'file'));
                    END IF;
                END $$;
                ALTER TABLE memory_l2 ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT NOW();
                ALTER TABLE memory_l3 ADD COLUMN IF NOT EXISTS fact_date DATE;
                ALTER TABLE memory_l3 ADD COLUMN IF NOT EXISTS fact_date_source TEXT NOT NULL DEFAULT 'source';
                ALTER TABLE memory_l3 ADD COLUMN IF NOT EXISTS source_occurred_at TIMESTAMPTZ;
                CREATE INDEX IF NOT EXISTS idx_memory_l3_fact_date
                    ON memory_l3 (fact_date DESC NULLS LAST, created_at DESC);
                ALTER TABLE message_digests ADD COLUMN IF NOT EXISTS is_group BOOLEAN;
                UPDATE message_digests d
                SET is_group = COALESCE(
                    (
                        SELECT bool_or(ma.is_group)
                        FROM messages_archive ma
                        WHERE ma.msg_id = ANY(d.source_msg_ids)
                    ),
                    (
                        SELECT bool_or(ma.is_group)
                        FROM messages_archive ma
                        WHERE ma.platform = d.platform
                          AND (ma.canonical_chat_id = d.chat_id OR ma.chat_id = d.chat_id)
                    ),
                    CASE
                        WHEN d.chat_id LIKE 'dm:%' THEN FALSE
                        WHEN d.chat_id LIKE '%:group:%' OR d.chat_id LIKE '%@g.us%' OR d.chat_id LIKE 'group.%' THEN TRUE
                        ELSE NULL
                    END
                )
                WHERE d.is_group IS NULL;
                CREATE TABLE IF NOT EXISTS sentiment_threads (
                    thread_id BIGSERIAL PRIMARY KEY,
                    thread_key TEXT NOT NULL UNIQUE,
                    source_kind TEXT NOT NULL CHECK (source_kind IN ('l1', 'message')),
                    category TEXT NOT NULL CHECK (category IN ('residents_dm', 'home_voice', 'group_chats', 'other_dm')),
                    platform TEXT NOT NULL DEFAULT 'voice',
                    chat_id TEXT NOT NULL DEFAULT '',
                    canonical_chat_id TEXT NOT NULL DEFAULT '',
                    chat_name TEXT NOT NULL DEFAULT '',
                    is_group BOOLEAN NOT NULL DEFAULT FALSE,
                    l2_session_id TEXT,
                    scope TEXT NOT NULL DEFAULT 'HOUSEHOLD'
                        CHECK (scope = 'HOUSEHOLD' OR scope ~ '^PRIVATE:[a-z0-9_]+$'),
                    started_at TIMESTAMPTZ NOT NULL,
                    ended_at TIMESTAMPTZ NOT NULL,
                    turn_count INTEGER NOT NULL DEFAULT 1,
                    message_count INTEGER NOT NULL DEFAULT 1,
                    participants JSONB NOT NULL DEFAULT '[]'::jsonb,
                    participant_ids TEXT[] NOT NULL DEFAULT '{}',
                    score DOUBLE PRECISION NOT NULL,
                    label TEXT NOT NULL CHECK (label IN ('positive', 'neutral', 'negative')),
                    confidence DOUBLE PRECISION NOT NULL DEFAULT 0.70,
                    opening_score DOUBLE PRECISION NOT NULL DEFAULT 0.0,
                    closing_score DOUBLE PRECISION NOT NULL DEFAULT 0.0,
                    arc TEXT NOT NULL DEFAULT 'steady_neutral',
                    emotions TEXT[] NOT NULL DEFAULT '{}',
                    topic TEXT NOT NULL DEFAULT '',
                    dialogue_preview TEXT NOT NULL DEFAULT '',
                    context_note TEXT NOT NULL DEFAULT '',
                    first_source_id BIGINT NOT NULL DEFAULT 0,
                    last_source_id BIGINT NOT NULL DEFAULT 0,
                    analyzer TEXT NOT NULL DEFAULT 'e5+lexicon+thread',
                    manual_override BOOLEAN NOT NULL DEFAULT FALSE,
                    manual_note TEXT NOT NULL DEFAULT '',
                    manual_updated_at TIMESTAMPTZ,
                    analyzed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                ALTER TABLE sentiment_threads ADD COLUMN IF NOT EXISTS manual_override BOOLEAN NOT NULL DEFAULT FALSE;
                ALTER TABLE sentiment_threads ADD COLUMN IF NOT EXISTS manual_note TEXT NOT NULL DEFAULT '';
                ALTER TABLE sentiment_threads ADD COLUMN IF NOT EXISTS manual_updated_at TIMESTAMPTZ;
                CREATE INDEX IF NOT EXISTS idx_sentiment_threads_ended ON sentiment_threads (ended_at DESC);
                CREATE INDEX IF NOT EXISTS idx_sentiment_threads_cat_ended ON sentiment_threads (category, ended_at DESC);
                CREATE INDEX IF NOT EXISTS idx_sentiment_threads_scope ON sentiment_threads (scope, ended_at DESC);
                CREATE INDEX IF NOT EXISTS idx_sentiment_threads_chat ON sentiment_threads (chat_id, ended_at DESC);
                CREATE INDEX IF NOT EXISTS idx_sentiment_threads_part ON sentiment_threads USING GIN (participant_ids);
                CREATE TABLE IF NOT EXISTS sentiment_records (
                    sentiment_id BIGSERIAL PRIMARY KEY,
                    source_kind TEXT NOT NULL CHECK (source_kind IN ('l1', 'message')),
                    source_id BIGINT NOT NULL,
                    thread_key TEXT,
                    category TEXT NOT NULL CHECK (category IN ('residents_dm', 'home_voice', 'group_chats', 'other_dm')),
                    platform TEXT NOT NULL DEFAULT 'voice',
                    chat_id TEXT NOT NULL DEFAULT '',
                    chat_name TEXT NOT NULL DEFAULT '',
                    is_group BOOLEAN NOT NULL DEFAULT FALSE,
                    speaker_id TEXT,
                    speaker_name TEXT NOT NULL DEFAULT '?',
                    scope TEXT NOT NULL DEFAULT 'HOUSEHOLD'
                        CHECK (scope = 'HOUSEHOLD' OR scope ~ '^PRIVATE:[a-z0-9_]+$'),
                    occurred_at TIMESTAMPTZ NOT NULL,
                    score DOUBLE PRECISION NOT NULL,
                    raw_score DOUBLE PRECISION,
                    context_adjusted BOOLEAN NOT NULL DEFAULT FALSE,
                    label TEXT NOT NULL CHECK (label IN ('positive', 'neutral', 'negative')),
                    confidence DOUBLE PRECISION NOT NULL DEFAULT 0.65,
                    emotions TEXT[] NOT NULL DEFAULT '{}',
                    excerpt TEXT NOT NULL DEFAULT '',
                    analyzer TEXT NOT NULL DEFAULT 'e5+lexicon+thread',
                    manual_override BOOLEAN NOT NULL DEFAULT FALSE,
                    manual_note TEXT NOT NULL DEFAULT '',
                    manual_updated_at TIMESTAMPTZ,
                    analyzed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    UNIQUE (source_kind, source_id)
                );
                ALTER TABLE sentiment_records ADD COLUMN IF NOT EXISTS thread_key TEXT;
                ALTER TABLE sentiment_records ADD COLUMN IF NOT EXISTS raw_score DOUBLE PRECISION;
                ALTER TABLE sentiment_records ADD COLUMN IF NOT EXISTS context_adjusted BOOLEAN NOT NULL DEFAULT FALSE;
                ALTER TABLE sentiment_records ADD COLUMN IF NOT EXISTS manual_override BOOLEAN NOT NULL DEFAULT FALSE;
                ALTER TABLE sentiment_records ADD COLUMN IF NOT EXISTS manual_note TEXT NOT NULL DEFAULT '';
                ALTER TABLE sentiment_records ADD COLUMN IF NOT EXISTS manual_updated_at TIMESTAMPTZ;
                CREATE INDEX IF NOT EXISTS idx_sentiment_occurred ON sentiment_records (occurred_at DESC);
                CREATE TABLE IF NOT EXISTS sentiment_training_examples (
                    example_id BIGSERIAL PRIMARY KEY,
                    text_sample TEXT NOT NULL,
                    label TEXT NOT NULL CHECK (label IN ('positive', 'neutral', 'negative')),
                    score DOUBLE PRECISION NOT NULL DEFAULT 0.0,
                    emotions TEXT[] NOT NULL DEFAULT '{}',
                    category TEXT NOT NULL DEFAULT 'all',
                    source TEXT NOT NULL DEFAULT 'manual',
                    source_ref TEXT UNIQUE,
                    note TEXT NOT NULL DEFAULT '',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE INDEX IF NOT EXISTS idx_sentiment_train_label
                    ON sentiment_training_examples (label, created_at DESC);
                CREATE TABLE IF NOT EXISTS calendar_accounts (
                    account_id SERIAL PRIMARY KEY,
                    provider TEXT NOT NULL DEFAULT 'google' CHECK (provider IN ('google')),
                    auth_type TEXT NOT NULL DEFAULT 'oauth2' CHECK (auth_type IN ('oauth2', 'service_account')),
                    label TEXT NOT NULL,
                    owner_id TEXT NOT NULL DEFAULT 'household' CHECK (owner_id <> ''),
                    email TEXT NOT NULL DEFAULT '',
                    credentials_json TEXT NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'connected', 'error')),
                    last_error TEXT NOT NULL DEFAULT '',
                    last_sync_at TIMESTAMPTZ,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE TABLE IF NOT EXISTS calendar_sources (
                    calendar_id SERIAL PRIMARY KEY,
                    name TEXT NOT NULL,
                    source_type TEXT NOT NULL CHECK (source_type IN ('ics', 'google')),
                    category TEXT NOT NULL DEFAULT 'shared' CHECK (category IN ('shared', 'private', 'work', 'family')),
                    owner_id TEXT NOT NULL DEFAULT 'household' CHECK (owner_id <> ''),
                    scope TEXT NOT NULL DEFAULT 'HOUSEHOLD' CHECK (scope = 'HOUSEHOLD' OR scope ~ '^PRIVATE:[a-z0-9_]+$'),
                    access_mode TEXT NOT NULL DEFAULT 'read_only' CHECK (access_mode IN ('read_only', 'read_write')),
                    is_work_busy BOOLEAN NOT NULL DEFAULT FALSE,
                    is_default_write BOOLEAN NOT NULL DEFAULT FALSE,
                    enabled BOOLEAN NOT NULL DEFAULT TRUE,
                    color TEXT NOT NULL DEFAULT '#3b82f6',
                    ics_url TEXT NOT NULL DEFAULT '',
                    account_id INTEGER REFERENCES calendar_accounts(account_id) ON DELETE CASCADE,
                    google_calendar_id TEXT NOT NULL DEFAULT '',
                    timezone TEXT NOT NULL DEFAULT 'Europe/Warsaw',
                    last_sync_at TIMESTAMPTZ,
                    last_error TEXT NOT NULL DEFAULT '',
                    events_count INTEGER NOT NULL DEFAULT 0,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE INDEX IF NOT EXISTS idx_calendar_sources_scope
                    ON calendar_sources (scope, enabled);
                CREATE INDEX IF NOT EXISTS idx_calendar_sources_account
                    ON calendar_sources (account_id);
                CREATE INDEX IF NOT EXISTS idx_sentiment_cat_occ ON sentiment_records (category, occurred_at DESC);
                CREATE INDEX IF NOT EXISTS idx_sentiment_scope ON sentiment_records (scope, occurred_at DESC);
                CREATE INDEX IF NOT EXISTS idx_sentiment_thread_occ ON sentiment_records (thread_key, occurred_at ASC);
                CREATE TABLE IF NOT EXISTS sentiment_reports (
                    report_id BIGSERIAL PRIMARY KEY,
                    filter_key TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'all',
                    platform TEXT,
                    chat_id TEXT,
                    speaker_id TEXT,
                    days INTEGER NOT NULL DEFAULT 30,
                    scope TEXT NOT NULL DEFAULT 'HOUSEHOLD',
                    sample_count INTEGER NOT NULL DEFAULT 0,
                    avg_score DOUBLE PRECISION NOT NULL DEFAULT 0.0,
                    headline TEXT NOT NULL DEFAULT '',
                    atmosphere_label TEXT NOT NULL DEFAULT '',
                    narrative TEXT NOT NULL DEFAULT '',
                    highlights_pos JSONB NOT NULL DEFAULT '[]'::jsonb,
                    tension_sources JSONB NOT NULL DEFAULT '[]'::jsonb,
                    dynamics TEXT NOT NULL DEFAULT '',
                    recommendations JSONB NOT NULL DEFAULT '[]'::jsonb,
                    model_used TEXT NOT NULL DEFAULT 'gemma-4-12b',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE INDEX IF NOT EXISTS idx_sentiment_reports_key ON sentiment_reports (filter_key, created_at DESC);

                -- Dedicated Shopping List (tracked separately & linked with memory_l3 category='shopping')
                CREATE TABLE IF NOT EXISTS shopping_items (
                    item_id BIGSERIAL PRIMARY KEY,
                    name TEXT NOT NULL,
                    norm_name TEXT NOT NULL,
                    quantity TEXT NOT NULL DEFAULT '',
                    unit TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL DEFAULT 'inne',
                    store TEXT NOT NULL DEFAULT '',
                    scope TEXT NOT NULL DEFAULT 'HOUSEHOLD',
                    status TEXT NOT NULL DEFAULT 'open',
                    priority TEXT NOT NULL DEFAULT 'normal',
                    estimated_price NUMERIC(10, 2),
                    currency TEXT NOT NULL DEFAULT 'PLN',
                    added_by TEXT NOT NULL DEFAULT 'przemek',
                    source TEXT NOT NULL DEFAULT 'manual',
                    note TEXT NOT NULL DEFAULT '',
                    l3_fact_id BIGINT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    bought_at TIMESTAMPTZ,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE INDEX IF NOT EXISTS idx_shopping_status_scope ON shopping_items (status, scope, updated_at DESC);
                CREATE INDEX IF NOT EXISTS idx_shopping_norm_name ON shopping_items (norm_name, status);

                -- Household Vehicles (cars & motorcycles for fuel, service, insurance, inspection tracking)
                CREATE TABLE IF NOT EXISTS vehicles (
                    vehicle_id BIGSERIAL PRIMARY KEY,
                    name TEXT NOT NULL,
                    vehicle_type TEXT NOT NULL DEFAULT 'car',
                    make TEXT NOT NULL DEFAULT '',
                    model TEXT NOT NULL DEFAULT '',
                    year INTEGER,
                    license_plate TEXT NOT NULL DEFAULT '',
                    vin TEXT NOT NULL DEFAULT '',
                    fuel_type TEXT NOT NULL DEFAULT 'PB95',
                    current_odometer_km INTEGER,
                    insurance_valid_until DATE,
                    inspection_valid_until DATE,
                    owner_id TEXT NOT NULL DEFAULT 'wspolne',
                    scope TEXT NOT NULL DEFAULT 'HOUSEHOLD',
                    active BOOLEAN NOT NULL DEFAULT TRUE,
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE INDEX IF NOT EXISTS idx_vehicles_active_scope ON vehicles (active, scope, name);

                -- Bills & Recurring Household/Personal Expenses (cadence supports recurring + 'once' one-time bills)
                CREATE TABLE IF NOT EXISTS recurring_expenses (
                    recurring_id BIGSERIAL PRIMARY KEY,
                    title TEXT NOT NULL,
                    amount NUMERIC(12, 2),
                    currency TEXT NOT NULL DEFAULT 'PLN',
                    category TEXT NOT NULL DEFAULT 'dom i rachunki',
                    merchant TEXT NOT NULL DEFAULT '',
                    scope TEXT NOT NULL DEFAULT 'HOUSEHOLD',
                    paid_by TEXT NOT NULL DEFAULT 'przemek',
                    payer_splits_json JSONB NOT NULL DEFAULT '[]'::jsonb,
                    amount_history_json JSONB NOT NULL DEFAULT '[]'::jsonb,
                    beneficiary TEXT NOT NULL DEFAULT 'dom',
                    cadence TEXT NOT NULL DEFAULT 'monthly',
                    interval_count INTEGER NOT NULL DEFAULT 1,
                    day_of_month INTEGER,
                    start_date DATE NOT NULL DEFAULT CURRENT_DATE,
                    end_date DATE,
                    next_due_date DATE NOT NULL DEFAULT CURRENT_DATE,
                    auto_log BOOLEAN NOT NULL DEFAULT TRUE,
                    remind_days_before INTEGER NOT NULL DEFAULT 3,
                    active BOOLEAN NOT NULL DEFAULT TRUE,
                    notes TEXT NOT NULL DEFAULT '',
                    vehicle_id BIGINT REFERENCES vehicles(vehicle_id) ON DELETE SET NULL,
                    vehicle_expense_type TEXT NOT NULL DEFAULT '',
                    last_generated_at TIMESTAMPTZ,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                ALTER TABLE recurring_expenses ALTER COLUMN amount DROP NOT NULL;
                ALTER TABLE recurring_expenses ADD COLUMN IF NOT EXISTS beneficiary TEXT NOT NULL DEFAULT 'dom';
                ALTER TABLE recurring_expenses ADD COLUMN IF NOT EXISTS vehicle_id BIGINT REFERENCES vehicles(vehicle_id) ON DELETE SET NULL;
                ALTER TABLE recurring_expenses ADD COLUMN IF NOT EXISTS vehicle_expense_type TEXT NOT NULL DEFAULT '';
                ALTER TABLE recurring_expenses ADD COLUMN IF NOT EXISTS payer_splits_json JSONB NOT NULL DEFAULT '[]'::jsonb;
                ALTER TABLE recurring_expenses ADD COLUMN IF NOT EXISTS amount_history_json JSONB NOT NULL DEFAULT '[]'::jsonb;
                CREATE INDEX IF NOT EXISTS idx_recurring_exp_due ON recurring_expenses (active, next_due_date ASC);

                -- Purchases, Bills & Vehicle Expenses (linked to local receipts/invoices/PDFs & memory_l3 category='finance')
                CREATE TABLE IF NOT EXISTS expenses (
                    expense_id BIGSERIAL PRIMARY KEY,
                    title TEXT NOT NULL,
                    amount NUMERIC(12, 2) NOT NULL,
                    currency TEXT NOT NULL DEFAULT 'PLN',
                    category TEXT NOT NULL DEFAULT 'inne',
                    merchant TEXT NOT NULL DEFAULT '',
                    scope TEXT NOT NULL DEFAULT 'HOUSEHOLD',
                    paid_by TEXT NOT NULL DEFAULT 'przemek',
                    payer_splits_json JSONB NOT NULL DEFAULT '[]'::jsonb,
                    beneficiary TEXT NOT NULL DEFAULT 'wspolne',
                    expense_date DATE NOT NULL DEFAULT CURRENT_DATE,
                    source TEXT NOT NULL DEFAULT 'manual',
                    expense_section TEXT NOT NULL DEFAULT 'purchases',
                    document_type TEXT NOT NULL DEFAULT 'other',
                    document_number TEXT NOT NULL DEFAULT '',
                    receipt_asset_uri TEXT,
                    recurring_id BIGINT REFERENCES recurring_expenses(recurring_id) ON DELETE SET NULL,
                    recurring_period_key TEXT UNIQUE,
                    vehicle_id BIGINT REFERENCES vehicles(vehicle_id) ON DELETE SET NULL,
                    vehicle_expense_type TEXT NOT NULL DEFAULT '',
                    odometer_km INTEGER,
                    fuel_liters NUMERIC(10, 3),
                    valid_until DATE,
                    items_json JSONB NOT NULL DEFAULT '[]'::jsonb,
                    utility_meta_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                    l3_fact_id BIGINT,
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                ALTER TABLE expenses ADD COLUMN IF NOT EXISTS beneficiary TEXT NOT NULL DEFAULT 'wspolne';
                ALTER TABLE expenses ADD COLUMN IF NOT EXISTS external_receipt_key TEXT;
                ALTER TABLE expenses ADD COLUMN IF NOT EXISTS expense_section TEXT NOT NULL DEFAULT 'purchases';
                ALTER TABLE expenses ADD COLUMN IF NOT EXISTS document_type TEXT NOT NULL DEFAULT 'other';
                ALTER TABLE expenses ADD COLUMN IF NOT EXISTS document_number TEXT NOT NULL DEFAULT '';
                ALTER TABLE expenses ADD COLUMN IF NOT EXISTS vehicle_id BIGINT REFERENCES vehicles(vehicle_id) ON DELETE SET NULL;
                ALTER TABLE expenses ADD COLUMN IF NOT EXISTS vehicle_expense_type TEXT NOT NULL DEFAULT '';
                ALTER TABLE expenses ADD COLUMN IF NOT EXISTS odometer_km INTEGER;
                ALTER TABLE expenses ADD COLUMN IF NOT EXISTS fuel_liters NUMERIC(10, 3);
                ALTER TABLE expenses ADD COLUMN IF NOT EXISTS valid_until DATE;
                ALTER TABLE expenses ADD COLUMN IF NOT EXISTS payer_splits_json JSONB NOT NULL DEFAULT '[]'::jsonb;
                ALTER TABLE expenses ADD COLUMN IF NOT EXISTS utility_meta_json JSONB NOT NULL DEFAULT '{}'::jsonb;
                CREATE INDEX IF NOT EXISTS idx_expenses_date_scope ON expenses (expense_date DESC, scope);
                CREATE INDEX IF NOT EXISTS idx_expenses_category ON expenses (category, expense_date DESC);
                CREATE INDEX IF NOT EXISTS idx_expenses_beneficiary ON expenses (beneficiary, expense_date DESC);
                CREATE INDEX IF NOT EXISTS idx_expenses_section_date ON expenses (expense_section, expense_date DESC);
                CREATE INDEX IF NOT EXISTS idx_expenses_vehicle_date ON expenses (vehicle_id, expense_date DESC) WHERE vehicle_id IS NOT NULL;
                CREATE UNIQUE INDEX IF NOT EXISTS idx_expenses_ext_receipt_key
                    ON expenses (external_receipt_key)
                    WHERE external_receipt_key IS NOT NULL;
                UPDATE expenses
                SET expense_section = 'bills'
                WHERE expense_section = 'purchases'
                  AND (recurring_id IS NOT NULL OR source IN ('recurring', 'bill', 'bill_onetime'));
                UPDATE expenses
                SET document_type = CASE
                    WHEN source LIKE 'eparagon_%' THEN 'ereceipt'
                    WHEN source = 'receipt' THEN 'receipt'
                    WHEN source = 'invoice' THEN 'invoice'
                    WHEN source = 'payment_confirmation' THEN 'payment_confirmation'
                    WHEN source IN ('recurring', 'bill', 'bill_onetime') THEN 'bill'
                    ELSE 'manual'
                END
                WHERE document_type = 'other';

                CREATE TABLE IF NOT EXISTS product_category_examples (
                    norm_name TEXT PRIMARY KEY,
                    sample_raw_name TEXT NOT NULL DEFAULT '',
                    sample_merchant TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'gemini' CHECK (source IN ('manual', 'gemini', 'seed')),
                    confidence DOUBLE PRECISION NOT NULL DEFAULT 0.92,
                    model_name TEXT NOT NULL DEFAULT '',
                    seen_count INTEGER NOT NULL DEFAULT 1,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE INDEX IF NOT EXISTS idx_prod_cat_ex_cat_src
                    ON product_category_examples (category, source, updated_at DESC);

                -- Relax legacy hardcoded przemek/marta CHECK constraints so any household works without schema edits
                DO $$
                DECLARE
                    rec RECORD;
                BEGIN
                    FOR rec IN
                        SELECT conrelid::regclass AS tbl, conname, pg_get_constraintdef(oid) AS def
                        FROM pg_constraint
                        WHERE contype = 'c'
                          AND connamespace = 'public'::regnamespace
                          AND pg_get_constraintdef(oid) ILIKE '%przemek%'
                    LOOP
                        EXECUTE format('ALTER TABLE %s DROP CONSTRAINT IF EXISTS %I', rec.tbl, rec.conname);
                        IF rec.def ILIKE '%PRIVATE:przemek%' THEN
                            IF rec.def ILIKE '%default_scope%' THEN
                                EXECUTE format(
                                    'ALTER TABLE %s ADD CONSTRAINT %I CHECK (default_scope = ''HOUSEHOLD'' OR default_scope ~ ''^PRIVATE:[a-z0-9_]+$'')',
                                    rec.tbl, rec.conname
                                );
                            ELSE
                                EXECUTE format(
                                    'ALTER TABLE %s ADD CONSTRAINT %I CHECK (scope = ''HOUSEHOLD'' OR scope ~ ''^PRIVATE:[a-z0-9_]+$'')',
                                    rec.tbl, rec.conname
                                );
                            END IF;
                        ELSIF rec.def ILIKE '%voice_access%' THEN
                            EXECUTE format(
                                'ALTER TABLE %s ADD CONSTRAINT %I CHECK (voice_access <> ''full'' OR LOWER(relation) IN (''domownik'', ''właściciel'', ''wlasciciel'', ''partner'', ''mąż'', ''maz'', ''żona'', ''zona'', ''owner'', ''adult'', ''parent'') OR person_id IN (''przemek'', ''marta''))',
                                rec.tbl, rec.conname
                            );
                        END IF;
                    END LOOP;
                END $$;

                -- E-Receipts Provider Accounts (Lidl Plus / Moja Biedronka / Rossmann PL / eBOK myORLEN / Mój TAURON)
                CREATE TABLE IF NOT EXISTS receipt_provider_accounts (
                    account_id SERIAL PRIMARY KEY,
                    provider TEXT NOT NULL CHECK (provider IN ('lidl', 'biedronka', 'rossmann', 'myorlen', 'tauron')),
                    label TEXT NOT NULL,
                    owner_id TEXT NOT NULL DEFAULT 'przemek' CHECK (owner_id <> ''),
                    default_scope TEXT NOT NULL DEFAULT 'HOUSEHOLD' CHECK (default_scope = 'HOUSEHOLD' OR default_scope ~ '^PRIVATE:[a-z0-9_]+$'),
                    default_beneficiary TEXT NOT NULL DEFAULT 'wspolne',
                    country TEXT NOT NULL DEFAULT 'PL',
                    language TEXT NOT NULL DEFAULT 'pl',
                    auth_mode TEXT NOT NULL DEFAULT 'oauth_token' CHECK (auth_mode IN ('oauth_token', 'session_token', 'imap_email', 'credentials')),
                    credentials_json TEXT NOT NULL DEFAULT '{}',
                    enabled BOOLEAN NOT NULL DEFAULT TRUE,
                    auto_sync_interval_minutes INTEGER NOT NULL DEFAULT 60,
                    auto_mark_shopping BOOLEAN NOT NULL DEFAULT FALSE,
                    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'connected', 'needs_reauth', 'error')),
                    last_error TEXT NOT NULL DEFAULT '',
                    last_sync_at TIMESTAMPTZ,
                    receipts_synced_count INTEGER NOT NULL DEFAULT 0,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                -- Live migration: widen provider & auth_mode CHECK constraints to include Rossmann PL, eBOK myORLEN & Mój TAURON
                DO $$
                DECLARE
                    rec RECORD;
                BEGIN
                    FOR rec IN
                        SELECT conname, pg_get_constraintdef(oid) AS def
                        FROM pg_constraint
                        WHERE conrelid = 'receipt_provider_accounts'::regclass
                          AND contype = 'c'
                    LOOP
                        IF rec.def ILIKE '%provider%' AND (rec.def NOT ILIKE '%rossmann%' OR rec.def NOT ILIKE '%myorlen%' OR rec.def NOT ILIKE '%tauron%') THEN
                            EXECUTE format('ALTER TABLE receipt_provider_accounts DROP CONSTRAINT %I', rec.conname);
                            ALTER TABLE receipt_provider_accounts
                                ADD CONSTRAINT receipt_provider_accounts_provider_check
                                CHECK (provider IN ('lidl', 'biedronka', 'rossmann', 'myorlen', 'tauron'));
                        ELSIF rec.def ILIKE '%auth_mode%' AND rec.def NOT ILIKE '%credentials%' THEN
                            EXECUTE format('ALTER TABLE receipt_provider_accounts DROP CONSTRAINT %I', rec.conname);
                            ALTER TABLE receipt_provider_accounts
                                ADD CONSTRAINT receipt_provider_accounts_auth_mode_check
                                CHECK (auth_mode IN ('oauth_token', 'session_token', 'imap_email', 'credentials'));
                        END IF;
                    END LOOP;
                END $$;
                UPDATE expenses
                SET beneficiary = CASE
                    WHEN scope = 'PRIVATE:przemek' THEN 'przemek'
                    WHEN scope = 'PRIVATE:marta' THEN 'marta'
                    WHEN category = 'przedszkole i dziecko' THEN 'romek'
                    WHEN category = 'dom i rachunki' THEN 'dom'
                    ELSE 'wspolne'
                END
                WHERE beneficiary IS NULL OR beneficiary = '';
                UPDATE recurring_expenses
                SET beneficiary = CASE
                    WHEN scope = 'PRIVATE:przemek' THEN 'przemek'
                    WHEN scope = 'PRIVATE:marta' THEN 'marta'
                    WHEN category = 'przedszkole i dziecko' THEN 'romek'
                    WHEN category = 'dom i rachunki' THEN 'dom'
                    ELSE 'wspolne'
                END
                WHERE beneficiary IS NULL OR beneficiary = '';

                -- Persistent Signal In-Place Editable Message Anchors (zero spam on household Signal chat!)
                CREATE TABLE IF NOT EXISTS signal_editable_messages (
                    board_key TEXT PRIMARY KEY,
                    target_chat TEXT NOT NULL,
                    is_group BOOLEAN NOT NULL DEFAULT TRUE,
                    original_timestamp BIGINT NOT NULL,
                    last_timestamp BIGINT NOT NULL,
                    edit_count INTEGER NOT NULL DEFAULT 0,
                    content_text TEXT NOT NULL DEFAULT '',
                    entries_json JSONB NOT NULL DEFAULT '[]'::jsonb,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );

                -- Domain Agents: per-agent config, runtime state (materialized views), and metrics
                CREATE TABLE IF NOT EXISTS agent_configs (
                    agent_name TEXT PRIMARY KEY,
                    enabled BOOLEAN NOT NULL DEFAULT TRUE,
                    interval_minutes INTEGER NOT NULL DEFAULT 30,
                    priority INTEGER NOT NULL DEFAULT 2,
                    config_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                    state_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                    last_run_at TIMESTAMPTZ,
                    last_status TEXT NOT NULL DEFAULT 'idle',
                    last_summary TEXT NOT NULL DEFAULT '',
                    last_error TEXT NOT NULL DEFAULT '',
                    runs_count INTEGER NOT NULL DEFAULT 0,
                    events_handled INTEGER NOT NULL DEFAULT 0,
                    llm_calls_count INTEGER NOT NULL DEFAULT 0,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );

                -- Domain Agents: persistent Event Bus for cross-domain collaboration
                CREATE TABLE IF NOT EXISTS agent_events (
                    event_id BIGSERIAL PRIMARY KEY,
                    event_type TEXT NOT NULL,
                    source_agent TEXT NOT NULL,
                    scope TEXT NOT NULL DEFAULT 'HOUSEHOLD',
                    payload_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                    correlation_id TEXT NOT NULL DEFAULT '',
                    processed_by_json JSONB NOT NULL DEFAULT '[]'::jsonb,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE INDEX IF NOT EXISTS idx_agent_events_type_created
                    ON agent_events (event_type, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_agent_events_created
                    ON agent_events (created_at DESC);

                -- Domain Agents: run audit trail
                CREATE TABLE IF NOT EXISTS agent_runs (
                    run_id BIGSERIAL PRIMARY KEY,
                    agent_name TEXT NOT NULL,
                    trigger_type TEXT NOT NULL DEFAULT 'schedule',
                    trigger_event_id BIGINT,
                    status TEXT NOT NULL DEFAULT 'ok',
                    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    finished_at TIMESTAMPTZ,
                    duration_ms INTEGER NOT NULL DEFAULT 0,
                    events_emitted INTEGER NOT NULL DEFAULT 0,
                    proposals_created INTEGER NOT NULL DEFAULT 0,
                    llm_calls INTEGER NOT NULL DEFAULT 0,
                    summary TEXT NOT NULL DEFAULT '',
                    error TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_agent_runs_agent_started
                    ON agent_runs (agent_name, started_at DESC);

                -- Domain Agents: Central Proactive Gatekeeper proposals (zero direct Signal spam / vault leak!)
                CREATE TABLE IF NOT EXISTS agent_proposals (
                    proposal_id BIGSERIAL PRIMARY KEY,
                    agent_name TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    title TEXT NOT NULL,
                    detail TEXT NOT NULL DEFAULT '',
                    scope TEXT NOT NULL DEFAULT 'HOUSEHOLD',
                    recipient TEXT NOT NULL DEFAULT 'household',
                    priority INTEGER NOT NULL DEFAULT 2,
                    dedup_key TEXT NOT NULL DEFAULT '',
                    payload_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                    status TEXT NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'accepted', 'dismissed', 'dispatched', 'expired')),
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    resolved_at TIMESTAMPTZ,
                    resolved_by TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_agent_proposals_status_created
                    ON agent_proposals (status, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_agent_proposals_dedup
                    ON agent_proposals (dedup_key, status);

                -- Pantry & Shopping Consumption Forecasting (PantryShoppingAgent)
                CREATE TABLE IF NOT EXISTS pantry_products (
                    product_id SERIAL PRIMARY KEY,
                    canonical_name TEXT NOT NULL UNIQUE,
                    display_name TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'spiżarnia',
                    perishable BOOLEAN NOT NULL DEFAULT FALSE,
                    default_unit TEXT NOT NULL DEFAULT 'szt',
                    track_consumption BOOLEAN NOT NULL DEFAULT TRUE,
                    auto_suggest_shopping BOOLEAN NOT NULL DEFAULT TRUE,
                    manual_cadence_days REAL,
                    avg_interval_days REAL,
                    daily_consumption_rate REAL,
                    last_purchased_at DATE,
                    last_quantity REAL NOT NULL DEFAULT 1.0,
                    last_unit TEXT NOT NULL DEFAULT 'szt',
                    last_store TEXT NOT NULL DEFAULT '',
                    last_price NUMERIC(10, 2),
                    purchase_count INTEGER NOT NULL DEFAULT 0,
                    estimated_runout_date DATE,
                    days_until_runout REAL,
                    trip_adjustment_days REAL NOT NULL DEFAULT 0.0,
                    trip_adjustment_note TEXT NOT NULL DEFAULT '',
                    reasoning TEXT NOT NULL DEFAULT '',
                    confidence REAL NOT NULL DEFAULT 0.35,
                    purchase_pattern TEXT NOT NULL DEFAULT 'auto',
                    detected_pattern TEXT NOT NULL DEFAULT 'recurring',
                    scope TEXT NOT NULL DEFAULT 'HOUSEHOLD',
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                ALTER TABLE pantry_products
                    ADD COLUMN IF NOT EXISTS purchase_pattern TEXT NOT NULL DEFAULT 'auto';
                ALTER TABLE pantry_products
                    ADD COLUMN IF NOT EXISTS detected_pattern TEXT NOT NULL DEFAULT 'recurring';
                CREATE INDEX IF NOT EXISTS idx_pantry_products_runout
                    ON pantry_products (track_consumption, days_until_runout ASC NULLS LAST);

                CREATE TABLE IF NOT EXISTS pantry_aliases (
                    alias_norm TEXT PRIMARY KEY,
                    raw_sample TEXT NOT NULL DEFAULT '',
                    product_id INTEGER NOT NULL REFERENCES pantry_products(product_id) ON DELETE CASCADE,
                    unit_hint TEXT NOT NULL DEFAULT '',
                    pack_size_hint REAL,
                    learned_by TEXT NOT NULL DEFAULT 'rule',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE INDEX IF NOT EXISTS idx_pantry_aliases_product
                    ON pantry_aliases (product_id);

                CREATE TABLE IF NOT EXISTS pantry_purchases (
                    purchase_id BIGSERIAL PRIMARY KEY,
                    product_id INTEGER NOT NULL REFERENCES pantry_products(product_id) ON DELETE CASCADE,
                    expense_id INTEGER,
                    purchased_at DATE NOT NULL,
                    quantity REAL NOT NULL DEFAULT 1.0,
                    unit TEXT NOT NULL DEFAULT 'szt',
                    price NUMERIC(10, 2),
                    store TEXT NOT NULL DEFAULT '',
                    raw_item_name TEXT NOT NULL DEFAULT '',
                    household_size_at_purchase REAL NOT NULL DEFAULT 3.0,
                    scope TEXT NOT NULL DEFAULT 'HOUSEHOLD',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE UNIQUE INDEX IF NOT EXISTS idx_pantry_purchases_dedup
                    ON pantry_purchases (expense_id, product_id, raw_item_name)
                    WHERE expense_id IS NOT NULL;
                CREATE INDEX IF NOT EXISTS idx_pantry_purchases_prod_date
                    ON pantry_purchases (product_id, purchased_at DESC);
                """
            )

    def backfill_temporal_dates(self) -> dict[str, int]:
        """Idempotently align historical `memory_l2` and `memory_l3` dates with original source/semantic dates.

        Preserves `created_at` (ingestion time) untouched while ensuring:
        - `memory_l2.started_at` / `updated_at` match the real min/max timestamps of linked chat/L1 sources.
        - `memory_l3.source_occurred_at`, `fact_date`, and `fact_date_source` reflect true source/semantic time.
        """
        stats = {"l2_chat_aligned": 0, "l2_voice_aligned": 0, "l3_dates_backfilled": 0}
        self.ensure_kg_links_schema()
        with self._tx() as cur:
            # 1. Align chat-backed memory_l2 started_at / updated_at to real MIN/MAX(messages_archive.sent_at)
            cur.execute(
                """
                UPDATE memory_l2 m
                SET started_at = sub.min_ts,
                    updated_at = sub.max_ts
                FROM (
                    SELECT l2_session_id, MIN(sent_at) AS min_ts, MAX(sent_at) AS max_ts
                    FROM messages_archive
                    WHERE l2_session_id IS NOT NULL
                    GROUP BY l2_session_id
                ) sub
                WHERE m.session_id = sub.l2_session_id
                  AND (
                      ABS(EXTRACT(EPOCH FROM (m.started_at - sub.min_ts))) > 60
                      OR ABS(EXTRACT(EPOCH FROM (m.updated_at - sub.max_ts))) > 60
                  )
                """
            )
            stats["l2_chat_aligned"] = int(cur.rowcount)

            # 2. Align voice-backed memory_l2 started_at / updated_at to real MIN/MAX(memory_l1.ts)
            cur.execute(
                """
                UPDATE memory_l2 m
                SET started_at = sub.min_ts,
                    updated_at = sub.max_ts
                FROM (
                    SELECT session_id, MIN(ts) AS min_ts, MAX(ts) AS max_ts
                    FROM memory_l1
                    WHERE session_id IS NOT NULL
                    GROUP BY session_id
                ) sub
                WHERE m.session_id = sub.session_id
                  AND (
                      ABS(EXTRACT(EPOCH FROM (m.started_at - sub.min_ts))) > 60
                      OR ABS(EXTRACT(EPOCH FROM (m.updated_at - sub.max_ts))) > 60
                  )
                """
            )
            stats["l2_voice_aligned"] = int(cur.rowcount)

            # 3. Backfill memory_l3 fact_date / fact_date_source / source_occurred_at for rows without fact_date
            cur.execute(
                """
                SELECT f.fact_id, f.content, f.created_at, f.source_occurred_at,
                       (SELECT MAX(l2.updated_at)
                        FROM memory_l3_sources s
                        JOIN memory_l2 l2 ON l2.session_id = s.l2_session_id
                        WHERE s.fact_id = f.fact_id) AS l2_max_ts
                FROM memory_l3 f
                WHERE f.fact_date IS NULL
                   OR (f.source_occurred_at IS NULL AND EXISTS (
                       SELECT 1 FROM memory_l3_sources s WHERE s.fact_id = f.fact_id
                   ))
                """
            )
            rows = cur.fetchall()
            for fid, content, created_at, existing_src_ts, l2_max_ts in rows:
                src_ts = l2_max_ts or existing_src_ts
                f_date, f_src, norm_src_dt = resolve_l3_fact_dates(
                    content=str(content or ""),
                    source_occurred_at=src_ts,
                    created_at=created_at,
                )
                cur.execute(
                    """
                    UPDATE memory_l3
                    SET fact_date = COALESCE(fact_date, %s),
                        fact_date_source = CASE WHEN fact_date IS NULL THEN %s ELSE fact_date_source END,
                        source_occurred_at = COALESCE(source_occurred_at, %s)
                    WHERE fact_id = %s
                    """,
                    (f_date, f_src, norm_src_dt, int(fid)),
                )
                stats["l3_dates_backfilled"] += 1
        return stats

    def upsert_kg_entity(self, *, kind: str, name: str, aliases: list[str] | None = None, scope: str = "HOUSEHOLD") -> int:
        eff_scope = scope if scope in ("HOUSEHOLD", "PRIVATE:przemek", "PRIVATE:marta") else "HOUSEHOLD"
        with self._tx() as cur:
            cur.execute(
                """
                INSERT INTO kg_entities (kind, name, aliases, scope)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (kind, name) DO UPDATE SET
                    aliases = ARRAY(SELECT DISTINCT unnest(kg_entities.aliases || EXCLUDED.aliases)),
                    scope = CASE
                        WHEN kg_entities.scope = 'HOUSEHOLD' OR EXCLUDED.scope = 'HOUSEHOLD' THEN 'HOUSEHOLD'
                        ELSE kg_entities.scope
                    END,
                    updated_at = NOW()
                RETURNING entity_id
                """,
                (kind, name, list(aliases or []), eff_scope),
            )
            return int(cur.fetchone()[0])

    def upsert_kg_relation(self, *, subject: str, predicate: str, obj: str, scope: str = "HOUSEHOLD") -> None:
        eff_scope = scope if scope in ("HOUSEHOLD", "PRIVATE:przemek", "PRIVATE:marta") else "HOUSEHOLD"
        with self._tx() as cur:
            cur.execute(
                """
                INSERT INTO kg_relations (subject_name, predicate, object_name, scope)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (subject_name, predicate, object_name) DO NOTHING
                """,
                (subject, predicate, obj, eff_scope),
            )

    def link_kg_entity_targets(
        self,
        entity_id: int,
        *,
        l3_ids: Sequence[int] = (),
        l2_session_ids: Sequence[str] = (),
        scope: str = "HOUSEHOLD",
    ) -> int:
        """Persist O(1) KG -> L3 / L2 navigation pointers into `kg_entity_links`."""
        eff_scope = scope if scope in ("HOUSEHOLD", "PRIVATE:przemek", "PRIVATE:marta") else "HOUSEHOLD"
        targets: list[tuple[str, str]] = []
        for fid in l3_ids or ():
            if fid is not None:
                targets.append(("l3", str(int(fid))))
        for sid in l2_session_ids or ():
            s = str(sid or "").strip()
            if s:
                targets.append(("l2", s))
        if not targets:
            return 0
        inserted = 0
        with self._tx() as cur:
            for ttype, tid in dict.fromkeys(targets):
                cur.execute(
                    """
                    INSERT INTO kg_entity_links (entity_id, target_type, target_id, scope)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (entity_id, target_type, target_id) DO UPDATE SET
                        scope = CASE
                            WHEN kg_entity_links.scope = 'HOUSEHOLD' OR EXCLUDED.scope = 'HOUSEHOLD' THEN 'HOUSEHOLD'
                            ELSE EXCLUDED.scope
                        END
                    """,
                    (int(entity_id), ttype, tid, eff_scope),
                )
                inserted += int(cur.rowcount)
        return inserted

    def rebuild_kg_links_and_scopes(self) -> dict[str, int]:
        """Backfill `kg_entity_links` and repair KG entity/relation scopes from their true L3/L2 provenance.

        Fail-Safe Private rule:
        - If a non-core KG entity only appears in `PRIVATE:<owner>` L3/L2 rows (0 HOUSEHOLD hits),
          its scope is tightened to `PRIVATE:<owner>`.
        - If a KG relation only has supporting L3/L2 rows in `PRIVATE:<owner>` (0 HOUSEHOLD hits),
          its scope is tightened to `PRIVATE:<owner>`.
        """
        self.ensure_kg_links_schema()
        stats = {"links_created": 0, "entities_repaired": 0, "relations_repaired": 0}

        def _entity_matches_text(name: str, aliases: Sequence[str], text_low: str) -> bool:
            if not text_low:
                return False
            for raw_label in (name, *(aliases or ())):
                lbl = str(raw_label or "").strip().lower()
                if not lbl or len(lbl) < 2:
                    continue
                if re.search(rf"(?<![a-ząćęłńóśźż0-9]){re.escape(lbl)}(?![a-ząćęłńóśźż0-9])", text_low):
                    return True
                toks = _extract_search_tokens(lbl, min_len=4)
                if not toks:
                    continue
                if len(toks) == 1:
                    st = _polish_word_stem(toks[0])
                    if re.search(rf"(?<![a-ząćęłńóśźż0-9]){re.escape(st)}", text_low):
                        return True
                else:
                    hits = sum(
                        1
                        for t in toks[:3]
                        if re.search(rf"(?<![a-ząćęłńóśźż0-9]){re.escape(_polish_word_stem(t))}", text_low)
                    )
                    if hits >= 2:
                        return True
            return False

        with self._tx() as cur:
            cur.execute("SELECT entity_id, kind, name, aliases, scope FROM kg_entities ORDER BY entity_id ASC")
            entities = cur.fetchall()
            cur.execute("SELECT relation_id, subject_name, predicate, object_name, scope FROM kg_relations ORDER BY relation_id ASC")
            relations = cur.fetchall()
            cur.execute("SELECT fact_id, scope, content FROM memory_l3")
            l3_rows = [(int(r[0]), str(r[1]), str(r[2] or "").lower()) for r in cur.fetchall()]
            cur.execute("SELECT session_id, scope, active_topic, rolling_summary FROM memory_l2")
            l2_rows = [
                (str(r[0]), str(r[1]), f"{r[2] or ''} {format_l2_rolling_summary(r[3])}".lower())
                for r in cur.fetchall()
            ]
            cur.execute("SELECT fact_id, l2_session_id FROM memory_l3_sources")
            l3_to_l2: dict[int, list[str]] = {}
            for fid, sid in cur.fetchall():
                l3_to_l2.setdefault(int(fid), []).append(str(sid))

            ent_scopes_by_name: dict[str, set[str]] = {}
            for eid, _kind, ename, aliases, cur_scope in entities:
                matched_scopes: set[str] = set()
                matched_l3: list[tuple[int, str]] = []
                matched_l2: list[tuple[str, str]] = []
                for fid, fscope, flow in l3_rows:
                    if _entity_matches_text(ename, aliases or (), flow):
                        matched_l3.append((fid, fscope))
                        matched_scopes.add(fscope)
                        for linked_sid in l3_to_l2.get(fid, ()):
                            matched_l2.append((linked_sid, fscope))
                for sid, l2scope, l2low in l2_rows:
                    if _entity_matches_text(ename, aliases or (), l2low):
                        matched_l2.append((sid, l2scope))
                        matched_scopes.add(l2scope)

                ent_scopes_by_name[str(ename).strip().lower()] = matched_scopes
                for fid, fscope in matched_l3:
                    cur.execute(
                        """
                        INSERT INTO kg_entity_links (entity_id, target_type, target_id, scope)
                        VALUES (%s, 'l3', %s, %s)
                        ON CONFLICT (entity_id, target_type, target_id) DO UPDATE SET scope = EXCLUDED.scope
                        """,
                        (int(eid), str(fid), fscope),
                    )
                    stats["links_created"] += int(cur.rowcount)
                for sid, l2scope in dict.fromkeys(matched_l2):
                    cur.execute(
                        """
                        INSERT INTO kg_entity_links (entity_id, target_type, target_id, scope)
                        VALUES (%s, 'l2', %s, %s)
                        ON CONFLICT (entity_id, target_type, target_id) DO UPDATE SET scope = EXCLUDED.scope
                        """,
                        (int(eid), sid, l2scope),
                    )
                    stats["links_created"] += int(cur.rowcount)

                # Tighten scope of non-core entities whose sources are strictly PRIVATE:<owner>
                priv_scopes = sorted(s for s in matched_scopes if s.startswith("PRIVATE:"))
                if (
                    str(ename).strip().lower() not in _CORE_HOUSEHOLD_ENTITY_NAMES
                    and priv_scopes
                    and "HOUSEHOLD" not in matched_scopes
                    and str(cur_scope) != priv_scopes[0]
                ):
                    cur.execute(
                        "UPDATE kg_entities SET scope = %s, updated_at = NOW() WHERE entity_id = %s",
                        (priv_scopes[0], int(eid)),
                    )
                    stats["entities_repaired"] += 1

            # Repair relation scopes from supporting L3/L2 rows and endpoint entity scopes
            for rid, rsub, rpred, robj, cur_scope in relations:
                rel_scopes: set[str] = set()
                for _fid, fscope, flow in l3_rows:
                    if _entity_matches_text(rsub, (), flow) and _entity_matches_text(robj, (), flow):
                        rel_scopes.add(fscope)
                for _sid, l2scope, l2low in l2_rows:
                    if _entity_matches_text(rsub, (), l2low) and _entity_matches_text(robj, (), l2low):
                        rel_scopes.add(l2scope)
                if not rel_scopes:
                    # Fall back to intersection/union of endpoint entity scopes (ignoring core household names)
                    for endp in (rsub, robj):
                        el = str(endp).strip().lower()
                        if el not in _CORE_HOUSEHOLD_ENTITY_NAMES:
                            rel_scopes |= ent_scopes_by_name.get(el, set())
                priv_rel = sorted(s for s in rel_scopes if s.startswith("PRIVATE:"))
                if priv_rel and "HOUSEHOLD" not in rel_scopes and str(cur_scope) != priv_rel[0]:
                    cur.execute("UPDATE kg_relations SET scope = %s WHERE relation_id = %s", (priv_rel[0], int(rid)))
                    stats["relations_repaired"] += 1

        return stats

    def load_kg_cache_snapshot(self) -> dict[str, Any]:
        """Load full KG (entities, relations, and KG -> L3/L2 provenance links) in one pooled transaction for Redis/RAM cache."""
        with self._tx() as cur:
            cur.execute("SELECT entity_id, kind, name, aliases, scope FROM kg_entities ORDER BY entity_id ASC")
            entities = [
                {
                    "id": int(r[0]),
                    "kind": str(r[1]),
                    "name": str(r[2]),
                    "aliases": list(r[3] or []),
                    "scope": str(r[4] or "HOUSEHOLD"),
                }
                for r in cur.fetchall()
            ]
            cur.execute(
                "SELECT relation_id, subject_name, predicate, object_name, scope, confirmed FROM kg_relations ORDER BY relation_id ASC"
            )
            relations = [
                {
                    "id": int(r[0]),
                    "subject": str(r[1]),
                    "predicate": str(r[2]),
                    "object": str(r[3]),
                    "scope": str(r[4] or "HOUSEHOLD"),
                    "confirmed": bool(r[5]),
                }
                for r in cur.fetchall()
            ]
            links_by_entity: dict[str, dict[str, list[dict[str, Any]]]] = {}
            try:
                cur.execute("SELECT entity_id, target_type, target_id, scope FROM kg_entity_links")
                for eid, ttype, tid, lscope in cur.fetchall():
                    bucket = links_by_entity.setdefault(str(int(eid)), {"l3": [], "l2": []})
                    if ttype == "l3":
                        try:
                            bucket["l3"].append({"id": int(tid), "scope": str(lscope or "HOUSEHOLD")})
                        except ValueError:
                            pass
                    elif ttype == "l2":
                        bucket["l2"].append({"id": str(tid), "scope": str(lscope or "HOUSEHOLD")})
            except Exception as exc:
                log.debug("kg_entity_links read skipped: %s", exc)
        return {"entities": entities, "relations": relations, "links": links_by_entity}

    def load_l3_cache_snapshot(self, *, max_facts: int = 5000) -> dict[str, Any]:
        """Load active, non-stale `memory_l3` facts + 1024-dim embeddings + source dates for in-RAM vector search."""
        lim = max(100, int(max_facts))
        with self._tx() as cur:
            cur.execute(
                """
                SELECT COUNT(*)
                FROM memory_l3
                WHERE NOT (flags && ARRAY['outdated', 'contradicted', 'duplicate', 'expired']::text[])
                  AND (expires_at IS NULL OR expires_at > NOW())
                """
            )
            total_active = int(cur.fetchone()[0] or 0)
            cur.execute(
                """
                SELECT f.fact_id, f.scope, f.content, f.owner_id, f.category, f.flags,
                       f.known_to, f.hidden_from, f.confirmed, f.embedding::text,
                       COALESCE(
                           f.fact_date,
                           f.source_occurred_at::date,
                           (SELECT MAX(l2.updated_at)::date
                            FROM memory_l3_sources s
                            JOIN memory_l2 l2 ON l2.session_id = s.l2_session_id
                            WHERE s.fact_id = f.fact_id),
                           f.created_at::date
                       ) AS source_date
                FROM memory_l3 f
                WHERE NOT (f.flags && ARRAY['outdated', 'contradicted', 'duplicate', 'expired']::text[])
                  AND (f.expires_at IS NULL OR f.expires_at > NOW())
                ORDER BY COALESCE(f.fact_date, f.source_occurred_at::date, f.created_at::date) DESC, f.created_at DESC
                LIMIT %s
                """,
                (lim,),
            )
            facts: list[dict[str, Any]] = []
            for r in cur.fetchall():
                src_dt = r[10]
                facts.append(
                    {
                        "fact_id": int(r[0]),
                        "scope": str(r[1]),
                        "content": str(r[2]),
                        "owner_id": str(r[3]),
                        "category": str(r[4]),
                        "flags": list(r[5] or []),
                        "known_to": list(r[6] or []),
                        "hidden_from": list(r[7] or []),
                        "confirmed": bool(r[8]),
                        "embedding": _parse_pgvector_text(r[9]),
                        "source_date": src_dt.isoformat() if hasattr(src_dt, "isoformat") else (str(src_dt) if src_dt else None),
                    }
                )
        return {
            "total_active": total_active,
            "complete": total_active <= lim,
            "facts": facts,
        }

    def fetch_l2_by_session_ids(
        self,
        session_ids: Sequence[str],
        *,
        allowed_scopes: Sequence[str],
        exclude_session_ids: Sequence[str] = (),
        limit: int = 4,
    ) -> list[dict[str, Any]]:
        """Fast PK lookup for KG/L3-guided T3 historical L2 escalation."""
        sids = [str(s) for s in (session_ids or ()) if s and str(s) not in set(exclude_session_ids or ())]
        scopes = [str(s) for s in (allowed_scopes or ()) if s]
        if not sids or not scopes:
            return []
        with self._tx() as cur:
            cur.execute(
                """
                SELECT session_id, zone, active_topic, rolling_summary, updated_at, scope
                FROM memory_l2
                WHERE session_id = ANY(%s)
                  AND scope = ANY(%s)
                ORDER BY updated_at DESC
                LIMIT %s
                """,
                (sids, scopes, max(1, min(int(limit), 10))),
            )
            return [
                {
                    "session_id": str(r[0]),
                    "zone": str(r[1]),
                    "topic": str(r[2] or ""),
                    "summary": format_l2_rolling_summary(r[3]),
                    "updated_at": r[4].isoformat() if r[4] else "",
                    "scope": str(r[5] or "HOUSEHOLD"),
                }
                for r in cur.fetchall()
            ]

    def fetch_l2_ids_for_l3_facts(self, fact_ids: Sequence[int]) -> list[str]:
        """Return `l2_session_id` provenance pointers linked to the given L3 fact IDs."""
        fids = [int(x) for x in (fact_ids or ()) if x is not None]
        if not fids:
            return []
        with self._tx() as cur:
            cur.execute(
                "SELECT DISTINCT l2_session_id FROM memory_l3_sources WHERE fact_id = ANY(%s)",
                (fids,),
            )
            return [str(r[0]) for r in cur.fetchall() if r[0]]

    def fetch_messages_by_l2_sessions(
        self,
        session_ids: Sequence[str],
        *,
        allowed_scopes: Sequence[str],
        limit: int = 4,
    ) -> list[dict[str, Any]]:
        """Fast indexed T4 drill-down into `messages_archive` for specific L2 session IDs."""
        sids = [str(s) for s in (session_ids or ()) if s]
        scopes = [str(s) for s in (allowed_scopes or ()) if s]
        if not sids or not scopes:
            return []
        with self._tx() as cur:
            cur.execute(
                """
                SELECT msg_id, platform, chat_name, is_group, sender_name, owner_user_id, kind, content, sent_at, scope
                FROM messages_archive
                WHERE l2_session_id = ANY(%s)
                  AND scope = ANY(%s)
                ORDER BY sent_at DESC
                LIMIT %s
                """,
                (sids, scopes, max(1, min(int(limit), 10))),
            )
            return [
                {
                    "msg_id": int(r[0]),
                    "platform": r[1],
                    "chat_name": r[2],
                    "is_group": bool(r[3]),
                    "sender_name": r[4],
                    "owner_user_id": r[5],
                    "kind": r[6],
                    "content": r[7],
                    "sent_at": r[8].isoformat() if r[8] else None,
                    "scope": str(r[9] or "HOUSEHOLD"),
                }
                for r in cur.fetchall()
            ]

    def fetch_l1_by_session_ids(
        self,
        session_ids: Sequence[str],
        *,
        allowed_scopes: Sequence[str],
        limit: int = 6,
    ) -> list[dict[str, Any]]:
        """Fast indexed T4 drill-down into raw `memory_l1` utterances for specific L2 session IDs."""
        sids = [str(s) for s in (session_ids or ()) if s]
        scopes = [str(s) for s in (allowed_scopes or ()) if s]
        if not sids or not scopes:
            return []
        with self._tx() as cur:
            cur.execute(
                """
                SELECT utterance_id, zone, speaker, COALESCE(text_refined, text) AS eff_text, ts, scope
                FROM memory_l1
                WHERE session_id = ANY(%s)
                  AND scope = ANY(%s)
                ORDER BY ts DESC
                LIMIT %s
                """,
                (sids, scopes, max(1, min(int(limit), 12))),
            )
            return [
                {
                    "utterance_id": int(r[0]),
                    "zone": str(r[1]),
                    "speaker": str(r[2] or "domownik"),
                    "text": str(r[3] or ""),
                    "ts": r[4].isoformat() if r[4] else "",
                    "scope": str(r[5] or "HOUSEHOLD"),
                }
                for r in cur.fetchall()
            ]

    def record_kb_job(self, *, kind: str, lookback_days: int, stats: Mapping[str, Any], status: str = "done") -> int:
        with self._tx() as cur:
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
        with self._tx() as cur:
            cur.execute(
                """
                INSERT INTO router_training_queue (query_text, predicted_label, confidence)
                VALUES (%s, %s, %s)
                """,
                (query_text, predicted_label, float(confidence)),
            )

    def pop_pending_router_samples(self, *, limit: int = 50) -> list[tuple[int, str]]:
        with self._tx() as cur:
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
        with self._tx() as cur:
            cur.execute("UPDATE router_training_queue SET processed = TRUE WHERE id = %s", (int(sample_id),))

    def save_router_example(self, query_text: str, label: str, *, source: str = "gemma") -> None:
        with self._tx() as cur:
            cur.execute(
                "INSERT INTO router_training_examples (query_text, label, source) VALUES (%s, %s, %s)",
                (query_text, label, source),
            )

    def load_router_examples(self) -> list[tuple[str, str, str]]:
        with self._tx() as cur:
            cur.execute("SELECT query_text, label, source FROM router_training_examples ORDER BY id ASC")
            return [(str(r[0]), str(r[1]), str(r[2])) for r in cur.fetchall()]

    def delete_l1_recent(self, zone: str, *, seconds: int = 60) -> int:
        """Delete recent L1 utterances in a zone (F16 'zapomnij' / REMOTE_AUDIENCE ~60s scrub)."""
        with self._tx() as cur:
            cur.execute(
                """
                DELETE FROM memory_l1
                WHERE zone = %s AND ts >= NOW() - (%s * INTERVAL '1 second')
                """,
                (zone, int(seconds)),
            )
            return int(cur.rowcount)

    # --- L2 rolling conversation state & historical thread search ---

    def upsert_l2_state(
        self,
        *,
        session_id: str,
        zone: str,
        state: Mapping[str, Any],
        embedding: list[float] | None = None,
        scope: str = "HOUSEHOLD",
        started_at: dt.datetime | None = None,
        updated_at: dt.datetime | None = None,
    ) -> None:
        """Persist L2 state permanently in PostgreSQL (expires_at = NULL) with real conversation `started_at`/`updated_at`."""
        vec_lit = format_pgvector(embedding) if embedding else None
        eff_scope = scope if scope in ("HOUSEHOLD", "PRIVATE:przemek", "PRIVATE:marta") else "HOUSEHOLD"
        eff_start = coerce_utc_datetime(started_at) if started_at is not None else coerce_utc_datetime(updated_at)
        eff_upd = coerce_utc_datetime(updated_at)
        with self._tx() as cur:
            cur.execute(
                """
                INSERT INTO memory_l2 (
                    session_id, zone, scope, participants, active_topic, positions, rolling_summary, embedding,
                    expires_at, started_at, updated_at
                ) VALUES (%s, %s, %s, %s::jsonb, %s, %s::jsonb, %s, %s::vector, NULL, COALESCE(%s, %s, NOW()), COALESCE(%s, NOW()))
                ON CONFLICT (session_id) DO UPDATE SET
                    started_at = LEAST(memory_l2.started_at, COALESCE(%s, memory_l2.started_at)),
                    updated_at = COALESCE(%s, NOW()),
                    scope = EXCLUDED.scope,
                    participants = EXCLUDED.participants,
                    active_topic = EXCLUDED.active_topic,
                    positions = EXCLUDED.positions,
                    rolling_summary = EXCLUDED.rolling_summary,
                    embedding = COALESCE(EXCLUDED.embedding, memory_l2.embedding)
                """,
                (
                    session_id,
                    zone,
                    eff_scope,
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
                    vec_lit,
                    eff_start,
                    eff_upd,
                    eff_upd,
                    eff_start,
                    eff_upd,
                ),
            )

    def set_l2_embedding(self, session_id: str, embedding: list[float]) -> None:
        with self._tx() as cur:
            cur.execute(
                "UPDATE memory_l2 SET embedding = %s::vector WHERE session_id = %s",
                (format_pgvector(embedding), str(session_id)),
            )

    def search_memory_l2(
        self,
        query: str,
        *,
        limit: int = 4,
        days: int = 365,
        query_embedding: Sequence[float] | None = None,
        max_vector_distance: float | None = None,
        exclude_session_ids: Sequence[str] = (),
        allowed_scopes: Sequence[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Hybrid RRF search over historical memory_l2 threads (GIN FTS + stem ILIKE + pgvector HNSW)."""
        q = (query or "").strip()
        if not q and not query_embedding:
            return []
        lim = max(1, min(int(limit), 12))
        excl = [str(s) for s in exclude_session_ids if s]
        scopes = [str(s) for s in (allowed_scopes if allowed_scopes is not None else ("HOUSEHOLD",)) if s]
        if not scopes:
            return []
        base_clauses = ["updated_at >= NOW() - (%s * INTERVAL '1 day')", "scope = ANY(%s)"]
        base_params: list[Any] = [int(days), scopes]
        if excl:
            base_clauses.append("NOT (session_id = ANY(%s))")
            base_params.append(excl)
        base_where = " AND ".join(base_clauses)

        rrf_k = 60.0
        scores: dict[str, float] = {}
        rows_by_id: dict[str, dict[str, Any]] = {}

        def _row_to_item(r: tuple[Any, ...]) -> dict[str, Any]:
            return {
                "session_id": str(r[0]),
                "zone": str(r[1]),
                "topic": str(r[2] or ""),
                "participants": list(r[3] or []),
                "summary": format_l2_rolling_summary(r[4]),
                "updated_at": r[5].isoformat() if r[5] else "",
                "scope": str(r[6] or "HOUSEHOLD"),
            }

        with self._tx() as cur:
            # 1. GIN FTS + Polish content-word stem ILIKE fallback
            fts_rows: list[tuple[Any, ...]] = []
            if q:
                cur.execute(
                    f"""
                    SELECT session_id, zone, active_topic, participants, rolling_summary, updated_at, scope
                    FROM memory_l2
                    WHERE {base_where}
                      AND search_tsv @@ plainto_tsquery('simple', %s)
                    ORDER BY ts_rank(search_tsv, plainto_tsquery('simple', %s)) DESC, updated_at DESC
                    LIMIT %s
                    """,
                    (*base_params, q, q, lim * 2),
                )
                fts_rows = cur.fetchall()
                if not fts_rows:
                    stop = {
                        "rozmawialiśmy", "ustaliliśmy", "zdecydowaliśmy", "uzgodniliśmy", "gadaliśmy",
                        "mówiliśmy", "wczoraj", "ostatnio", "wcześniej", "kiedyś", "wtedy", "temu",
                        "tydzień", "miesiąc", "zeszłym", "tygodniu", "miesiącu", "roku", "przypomnij",
                        "pamiętasz", "naszą", "nasza", "naszej", "rozmowę", "rozmowie", "rozmowa",
                        "dyskusja", "dyskusji", "temat", "sprawie", "wątek", "wątku", "czym", "jakie",
                        "było", "były", "jest", "kiedy", "gdzie", "marta", "przemek", "czacie", "whatsappie",
                    }
                    tokens = [t for t in re.findall(r"[a-ząćęłńóśźż0-9]{4,}", q.lower()) if t not in stop]
                    if tokens:
                        like_parts: list[str] = []
                        like_params: list[Any] = []
                        for tok in sorted(tokens, key=len, reverse=True)[:4]:
                            stem = tok[: max(4, len(tok) - 2)]
                            like_parts.append("(active_topic ILIKE %s OR rolling_summary ILIKE %s)")
                            like_params.extend([f"%{stem}%", f"%{stem}%"])
                        cur.execute(
                            f"""
                            SELECT session_id, zone, active_topic, participants, rolling_summary, updated_at, scope
                            FROM memory_l2
                            WHERE {base_where}
                              AND ({' OR '.join(like_parts)})
                            ORDER BY updated_at DESC
                            LIMIT %s
                            """,
                            (*base_params, *like_params, lim * 2),
                        )
                        fts_rows = cur.fetchall()

            for rank, r in enumerate(fts_rows, start=1):
                item = _row_to_item(r)
                sid = item["session_id"]
                rows_by_id[sid] = item
                scores[sid] = scores.get(sid, 0.0) + 1.0 / (rrf_k + rank)

            # 2. Vector semantic search (pgvector HNSW cosine distance)
            if query_embedding:
                vec_lit = format_pgvector(query_embedding)
                if max_vector_distance is not None:
                    cur.execute(
                        f"""
                        SELECT session_id, zone, active_topic, participants, rolling_summary, updated_at, scope
                        FROM memory_l2
                        WHERE {base_where}
                          AND embedding IS NOT NULL
                          AND (embedding <=> %s::vector) <= %s
                        ORDER BY embedding <=> %s::vector ASC
                        LIMIT %s
                        """,
                        (*base_params, vec_lit, float(max_vector_distance), vec_lit, lim * 2),
                    )
                else:
                    cur.execute(
                        f"""
                        SELECT session_id, zone, active_topic, participants, rolling_summary, updated_at, scope
                        FROM memory_l2
                        WHERE {base_where}
                          AND embedding IS NOT NULL
                        ORDER BY embedding <=> %s::vector ASC
                        LIMIT %s
                        """,
                        (*base_params, vec_lit, lim * 2),
                    )
                for rank, r in enumerate(cur.fetchall(), start=1):
                    item = _row_to_item(r)
                    sid = item["session_id"]
                    rows_by_id[sid] = item
                    scores[sid] = scores.get(sid, 0.0) + 1.0 / (rrf_k + rank)

        ranked = sorted(scores.keys(), key=lambda sid: scores[sid], reverse=True)[:lim]
        return [rows_by_id[sid] for sid in ranked]

    def fetch_uncompressed_chat_batches(
        self,
        *,
        max_batches: int = 12,
        max_msgs_per_batch: int = 30,
        platform: str | None = None,
        gap_days: int = 7,
        date_from: dt.date | dt.datetime | str | None = None,
        date_to: dt.date | dt.datetime | str | None = None,
        days: int | None = None,
    ) -> list[dict[str, Any]]:
        """Group uncompressed messages_archive rows (HOUSEHOLD + PRIVATE:* isolated per scope!) into chronological batches."""
        clauses = ["compressed_to_l2 = FALSE"]
        params: list[Any] = []
        if platform in ("whatsapp", "messenger", "signal"):
            clauses.append("platform = %s")
            params.append(platform)
        self._append_date_window_clauses(
            clauses,
            params,
            "sent_at",
            days=days,
            date_from=date_from,
            date_to=date_to,
        )
        row_limit = max(100, int(max_batches) * int(max_msgs_per_batch) * 2)
        params.append(row_limit)
        with self._tx() as cur:
            cur.execute(
                f"""
                SELECT msg_id, platform, COALESCE(canonical_chat_id, chat_id) AS eff_chat_id,
                       chat_name, is_group, sender_name, owner_user_id, scope, kind, content, sent_at
                FROM messages_archive
                WHERE {' AND '.join(clauses)}
                ORDER BY platform ASC, COALESCE(canonical_chat_id, chat_id) ASC, scope ASC, sent_at ASC, msg_id ASC
                LIMIT %s
                """,
                tuple(params),
            )
            rows = cur.fetchall()

        batches: list[dict[str, Any]] = []
        cur_batch: dict[str, Any] | None = None
        last_sent: dt.datetime | None = None
        gap_delta = dt.timedelta(days=max(1, int(gap_days)))

        for r in rows:
            msg = {
                "msg_id": int(r[0]),
                "platform": str(r[1]),
                "chat_id": str(r[2]),
                "chat_name": str(r[3] or r[2]),
                "is_group": bool(r[4]),
                "sender_name": str(r[5] or "?"),
                "owner_user_id": str(r[6] or "przemek"),
                "scope": str(r[7] or "HOUSEHOLD"),
                "kind": str(r[8] or "text"),
                "content": str(r[9] or ""),
                "sent_at": r[10],
            }
            need_new = (
                cur_batch is None
                or cur_batch["platform"] != msg["platform"]
                or cur_batch["chat_id"] != msg["chat_id"]
                or cur_batch["scope"] != msg["scope"]
                or len(cur_batch["messages"]) >= max_msgs_per_batch
                or (last_sent is not None and msg["sent_at"] is not None and (msg["sent_at"] - last_sent) > gap_delta)
            )
            if need_new:
                if len(batches) >= max_batches:
                    break
                cur_batch = {
                    "platform": msg["platform"],
                    "chat_id": msg["chat_id"],
                    "chat_name": msg["chat_name"],
                    "is_group": msg["is_group"],
                    "owner_user_id": msg["owner_user_id"],
                    "scope": msg["scope"],
                    "messages": [],
                }
                batches.append(cur_batch)
            cur_batch["messages"].append(msg)
            last_sent = msg["sent_at"]
        return batches

    def mark_messages_compressed_to_l2(
        self,
        msg_ids: Sequence[int],
        l2_session_id: str | None,
    ) -> int:
        ids = [int(x) for x in msg_ids]
        if not ids:
            return 0
        with self._tx() as cur:
            cur.execute(
                """
                UPDATE messages_archive
                SET compressed_to_l2 = TRUE,
                    l2_session_id = %s
                WHERE msg_id = ANY(%s)
                """,
                (l2_session_id, ids),
            )
            return int(cur.rowcount)

    def get_l2_state(self, session_id: str) -> dict[str, Any] | None:
        with self._tx() as cur:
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

    # --- Unified STRICT_LOCAL Message Archive & Bridge Health (Signal / WhatsApp RO / Messenger RO) ---

    def _load_bridge_identities(self, platform: str) -> tuple[dict[str, dict[str, str]], dict[str, dict[str, str]]]:
        """Read-only 60s-cached `(msg_by_mxid, portal_by_mxid)` from `mautrix_whatsapp` / `mautrix_meta`."""
        pl = (platform or "").strip().lower()
        dbname = "mautrix_whatsapp" if pl == "whatsapp" else ("mautrix_meta" if pl == "messenger" else "")
        if not dbname:
            return {}, {}
        now_m = time.monotonic()
        cached = self._bridge_ident_cache.get(dbname)
        if cached is not None and (now_m - cached[0]) < 60.0:
            return cached[1], cached[2]
        msg_map: dict[str, dict[str, str]] = {}
        portal_map: dict[str, dict[str, str]] = {}
        conn = None
        try:
            conn = self._connect_sibling_db(dbname)
            with conn.cursor() as cur:
                cur.execute("SELECT mxid, id, room_type, COALESCE(receiver, '') FROM portal WHERE mxid IS NOT NULL")
                for mxid, pid, rtype, rec in cur.fetchall():
                    if mxid and pid:
                        portal_map[str(mxid)] = {
                            "remote_id": str(pid),
                            "room_type": str(rtype or ""),
                            "receiver": str(rec or ""),
                        }
                cur.execute("SELECT mxid, id, COALESCE(part_id, ''), room_id FROM message WHERE mxid IS NOT NULL")
                for mxid, mid, part_id, rid in cur.fetchall():
                    if mxid and mid:
                        mid_s = str(mid)
                        part_s = str(part_id or "")
                        if pl == "whatsapp":
                            # mautrix_whatsapp message.id = "<room_jid>:<sender_key>:<wa_stanza_id>"
                            # The final segment is the universal WhatsApp stanza ID shared across ALL paired accounts!
                            stanza = mid_s.rsplit(":", 1)[-1] if ":" in mid_s else mid_s
                            remote_mid = f"wa:{stanza}{f':{part_s}' if part_s else ''}"
                        else:
                            remote_mid = f"meta:{mid_s}{f':{part_s}' if part_s else ''}"
                        msg_map[str(mxid)] = {
                            "remote_msg_id": remote_mid,
                            "remote_room_id": str(rid or ""),
                        }
        except Exception as exc:
            log.debug("Could not inspect bridge identities in %s: %s", dbname, exc)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
        self._bridge_ident_cache[dbname] = (now_m, msg_map, portal_map)
        return msg_map, portal_map

    def lookup_bridge_event_identity(
        self,
        platform: str,
        *,
        event_id: str = "",
        room_id: str = "",
        owner_user_id: str = "",
        is_spouse_dm: bool = False,
    ) -> dict[str, Any]:
        """Resolve canonical `(canonical_chat_id, remote_msg_id, is_group, remote_chat_id)` across paired accounts."""
        pl = (platform or "").strip().lower()
        owner_low = (owner_user_id or "przemek").strip().lower()
        msg_map, portal_map = self._load_bridge_identities(pl)
        m_info = msg_map.get(event_id or "")
        p_info = portal_map.get(room_id or "")

        remote_msg_id = m_info["remote_msg_id"] if m_info else None
        is_group_portal: bool | None = None
        remote_chat_id: str | None = None
        canonical_chat_id: str | None = None
        if p_info:
            remote_chat_id = p_info["remote_id"]
            is_group_portal = p_info["room_type"] != "dm"
        if is_spouse_dm:
            canonical_chat_id = f"dm:{pl}:marta+przemek"
        elif p_info:
            rid = p_info["remote_id"]
            if p_info["room_type"] == "dm":
                # Private 1:1 DM with a 3rd party: keep strictly partitioned per resident owner!
                canonical_chat_id = f"dm:{pl}:{owner_low}:{rid}"
            else:
                # Shared group chat: identical canonical ID across Przemek's & Marta's pairings!
                canonical_chat_id = f"{pl}:group:{rid}"
        elif m_info and m_info.get("remote_room_id"):
            rr = m_info["remote_room_id"]
            remote_chat_id = rr
            if rr.endswith("@g.us"):
                is_group_portal = True
                canonical_chat_id = f"{pl}:group:{rr}"
        if not canonical_chat_id and room_id:
            canonical_chat_id = room_id
        return {
            "canonical_chat_id": canonical_chat_id,
            "remote_msg_id": remote_msg_id,
            "is_group": is_group_portal,
            "remote_chat_id": remote_chat_id,
        }

    def save_archived_message(
        self,
        *,
        platform: str,
        external_event_id: str,
        chat_id: str,
        chat_name: str,
        is_group: bool,
        sender_name: str,
        owner_user_id: str,
        content: str,
        kind: str = "text",
        scope: str = "HOUSEHOLD",
        asr_confidence: float | None = None,
        sent_at: dt.datetime | None = None,
        sender_id: str | None = None,
        sender_person_id: str | None = None,
        media_url: str | None = None,
        media_mime: str | None = None,
        canonical_chat_id: str | None = None,
        remote_msg_id: str | None = None,
    ) -> int | None:
        """Persist an incoming message idempotently across multiple paired resident accounts.

        Deduplicates by:
        1. Exact `external_event_id` (shared Matrix room / re-sync).
        2. Cross-pairing `(platform, remote_msg_id)` (same WA/Messenger/Signal message in two separate portals).
        3. Fallback `(platform, canonical_chat_id, content_hash)` within ±65s & matching sender (exports / Signal).

        When a second resident account observes an already-archived message, merges `owner_user_id` into
        `seen_by_owners` and automatically promotes the canonical chat from `PRIVATE:*` to `HOUSEHOLD`
        (unless manually locked in `chat_scope_overrides`), returning `None` so zero duplicate digests/L2 are created.
        """
        eff_owner = (owner_user_id or "przemek").strip().lower()
        eff_canon = (canonical_chat_id or chat_id or "").strip()
        eff_rmid = (remote_msg_id or "").strip() or None
        eff_hash = message_content_hash(content) or None
        eff_sent = sent_at or dt.datetime.now(dt.timezone.utc)
        raw_kind = (kind or "text").strip().lower()
        eff_kind = raw_kind if raw_kind in ("text", "voice", "image", "video", "file") else "text"

        with self._tx() as cur:
            # 0. Hard ignore-list guard: ignored 1:1 and group chats are NEVER archived
            if self._is_chat_ignored_cur(
                cur,
                platform=platform,
                chat_id=chat_id,
                canonical_chat_id=eff_canon,
                chat_name=chat_name,
            ):
                return None

            # 1. Check existing row by external_event_id, remote_msg_id, or cross-pairing content fingerprint
            existing: tuple[Any, ...] | None = None
            cur.execute(
                """
                SELECT msg_id, scope, seen_by_owners, COALESCE(canonical_chat_id, chat_id), chat_id
                FROM messages_archive
                WHERE external_event_id = %s
                LIMIT 1
                """,
                (external_event_id,),
            )
            existing = cur.fetchone()
            if existing is None and eff_rmid:
                cur.execute(
                    """
                    SELECT msg_id, scope, seen_by_owners, COALESCE(canonical_chat_id, chat_id), chat_id
                    FROM messages_archive
                    WHERE platform = %s AND remote_msg_id = %s
                    LIMIT 1
                    """,
                    (platform, eff_rmid),
                )
                existing = cur.fetchone()
            if existing is None and eff_hash and eff_canon:
                # Cross-pairing content_hash fallback ONLY:
                # 1. NEVER collapses two messages from the SAME owner (e.g. photo burst "[Zdjęcie]" or repeated "Ok").
                # 2. NEVER collapses two messages with DIFFERENT non-NULL remote_msg_ids or DIFFERENT media_urls.
                sender_key = (sender_person_id or "").strip().lower()
                sender_nm_low = strip_bridge_suffix(sender_name or "").lower()
                cur.execute(
                    """
                    SELECT msg_id, scope, seen_by_owners, COALESCE(canonical_chat_id, chat_id), chat_id,
                           COALESCE(LOWER(sender_person_id), ''), LOWER(sender_name)
                    FROM messages_archive
                    WHERE platform = %s
                      AND COALESCE(canonical_chat_id, chat_id) = %s
                      AND content_hash = %s
                      AND owner_user_id <> %s
                      AND NOT (%s = ANY(seen_by_owners))
                      AND (%s IS NULL OR remote_msg_id IS NULL OR remote_msg_id = %s)
                      AND (%s IS NULL OR media_url IS NULL OR media_url = %s)
                      AND ABS(EXTRACT(EPOCH FROM (sent_at - %s))) <= 65
                    ORDER BY ABS(EXTRACT(EPOCH FROM (sent_at - %s))) ASC, msg_id ASC
                    LIMIT 5
                    """,
                    (
                        platform,
                        eff_canon,
                        eff_hash,
                        eff_owner,
                        eff_owner,
                        eff_rmid,
                        eff_rmid,
                        media_url,
                        media_url,
                        eff_sent,
                        eff_sent,
                    ),
                )
                for cand in cur.fetchall():
                    c_pid, c_sname = str(cand[5] or ""), strip_bridge_suffix(str(cand[6] or "")).lower()
                    same_sender = (
                        (bool(sender_key) and bool(c_pid) and sender_key == c_pid)
                        or (bool(sender_nm_low) and bool(c_sname) and sender_nm_low == c_sname)
                        or (not sender_key and not c_pid and not sender_nm_low)
                    )
                    if same_sender:
                        existing = cand[:5]
                        break
            if existing is None and eff_hash and eff_canon and (
                external_event_id.startswith("fb_export:") or external_event_id.startswith("wa_export:")
            ):
                # Offline ZIP/JSON import overlapping with live Matrix/bridge messages from the SAME owner:
                # deduplicate tightly (±15s + exact content_hash + same sender) against live non-export rows!
                sender_key = (sender_person_id or "").strip().lower()
                sender_nm_low = strip_bridge_suffix(sender_name or "").lower()
                cur.execute(
                    """
                    SELECT msg_id, scope, seen_by_owners, COALESCE(canonical_chat_id, chat_id), chat_id,
                           COALESCE(LOWER(sender_person_id), ''), LOWER(sender_name)
                    FROM messages_archive
                    WHERE platform = %s
                      AND COALESCE(canonical_chat_id, chat_id) = %s
                      AND content_hash = %s
                      AND external_event_id NOT LIKE 'fb_export:%%'
                      AND external_event_id NOT LIKE 'wa_export:%%'
                      AND ABS(EXTRACT(EPOCH FROM (sent_at - %s))) <= 15
                    ORDER BY ABS(EXTRACT(EPOCH FROM (sent_at - %s))) ASC, msg_id ASC
                    LIMIT 5
                    """,
                    (platform, eff_canon, eff_hash, eff_sent, eff_sent),
                )
                for cand in cur.fetchall():
                    c_pid, c_sname = str(cand[5] or ""), strip_bridge_suffix(str(cand[6] or "")).lower()
                    same_sender = (
                        (bool(sender_key) and bool(c_pid) and sender_key == c_pid)
                        or (bool(sender_nm_low) and bool(c_sname) and sender_nm_low == c_sname)
                        or (not sender_key and not c_pid and not sender_nm_low)
                    )
                    if same_sender:
                        existing = cand[:5]
                        break

            if existing is not None:
                ex_mid, ex_scope, ex_seen, ex_canon, ex_cid = existing
                merged_seen = sorted({str(x).lower() for x in (ex_seen or []) if x} | {eff_owner})
                cur.execute(
                    """
                    UPDATE messages_archive
                    SET seen_by_owners = %s,
                        canonical_chat_id = COALESCE(canonical_chat_id, %s),
                        remote_msg_id = COALESCE(remote_msg_id, %s),
                        content_hash = COALESCE(content_hash, %s),
                        media_url = COALESCE(media_url, %s),
                        media_mime = COALESCE(media_mime, %s),
                        sender_id = COALESCE(sender_id, %s),
                        sender_person_id = COALESCE(sender_person_id, %s)
                    WHERE msg_id = %s
                    """,
                    (
                        merged_seen,
                        eff_canon,
                        eff_rmid,
                        eff_hash,
                        media_url,
                        media_mime,
                        sender_id,
                        sender_person_id,
                        int(ex_mid),
                    ),
                )
                # If BOTH Przemek and Marta observed the same message/chat, auto-promote to HOUSEHOLD (unless locked)!
                if {"przemek", "marta"}.issubset(set(merged_seen)) and str(ex_scope or "").startswith("PRIVATE:"):
                    cur.execute(
                        """
                        SELECT scope FROM chat_scope_overrides
                        WHERE platform = %s AND chat_id IN (%s, %s, %s)
                        LIMIT 1
                        """,
                        (platform, str(ex_canon), str(ex_cid), chat_id),
                    )
                    ov_row = cur.fetchone()
                    if ov_row is None:
                        cur.execute(
                            """
                            UPDATE messages_archive
                            SET scope = 'HOUSEHOLD'
                            WHERE platform = %s AND (COALESCE(canonical_chat_id, chat_id) = %s OR chat_id = %s)
                            """,
                            (platform, str(ex_canon), str(ex_cid)),
                        )
                        cur.execute(
                            "UPDATE message_digests SET scope = 'HOUSEHOLD' WHERE platform = %s AND chat_id IN (%s, %s, %s)",
                            (platform, str(ex_canon), str(ex_cid), chat_id),
                        )
                        cur.execute(
                            """
                            UPDATE memory_l2
                            SET scope = 'HOUSEHOLD'
                            WHERE session_id IN (
                                SELECT DISTINCT l2_session_id FROM messages_archive
                                WHERE platform = %s AND (COALESCE(canonical_chat_id, chat_id) = %s OR chat_id = %s)
                                  AND l2_session_id IS NOT NULL
                            )
                            """,
                            (platform, str(ex_canon), str(ex_cid)),
                        )
                return None

            # If this is a brand-new message in a canonical chat ALREADY observed by the other resident,
            # auto-promote to HOUSEHOLD (unless manually overridden in chat_scope_overrides).
            eff_scope = scope
            if eff_canon and str(scope or "").startswith("PRIVATE:") and eff_owner in ("przemek", "marta"):
                other_owner = "marta" if eff_owner == "przemek" else "przemek"
                cur.execute(
                    """
                    SELECT 1 FROM messages_archive
                    WHERE platform = %s
                      AND COALESCE(canonical_chat_id, chat_id) = %s
                      AND (owner_user_id = %s OR %s = ANY(seen_by_owners))
                    LIMIT 1
                    """,
                    (platform, eff_canon, other_owner, other_owner),
                )
                if cur.fetchone() is not None:
                    cur.execute(
                        """
                        SELECT scope FROM chat_scope_overrides
                        WHERE platform = %s AND chat_id IN (%s, %s)
                        LIMIT 1
                        """,
                        (platform, eff_canon, chat_id),
                    )
                    if cur.fetchone() is None:
                        eff_scope = "HOUSEHOLD"
                        cur.execute(
                            """
                            UPDATE messages_archive
                            SET scope = 'HOUSEHOLD'
                            WHERE platform = %s AND COALESCE(canonical_chat_id, chat_id) = %s
                              AND scope LIKE 'PRIVATE:%%'
                            """,
                            (platform, eff_canon),
                        )
                        cur.execute(
                            """
                            UPDATE message_digests
                            SET scope = 'HOUSEHOLD'
                            WHERE platform = %s AND (chat_id = %s OR chat_id = %s)
                              AND scope LIKE 'PRIVATE:%%'
                            """,
                            (platform, eff_canon, chat_id),
                        )
                        cur.execute(
                            """
                            UPDATE memory_l2
                            SET scope = 'HOUSEHOLD'
                            WHERE session_id IN (
                                SELECT DISTINCT l2_session_id FROM messages_archive
                                WHERE platform = %s AND COALESCE(canonical_chat_id, chat_id) = %s
                                  AND l2_session_id IS NOT NULL
                            )
                            """,
                            (platform, eff_canon),
                        )

            cur.execute(
                """
                INSERT INTO messages_archive (
                    platform, external_event_id, chat_id, canonical_chat_id, remote_msg_id, content_hash, seen_by_owners,
                    chat_name, is_group, sender_name, sender_id, sender_person_id,
                    owner_user_id, scope, kind, content, media_url, media_mime, asr_confidence, sent_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT DO NOTHING
                RETURNING msg_id
                """,
                (
                    platform,
                    external_event_id,
                    chat_id,
                    eff_canon,
                    eff_rmid,
                    eff_hash,
                    [eff_owner],
                    chat_name,
                    bool(is_group),
                    sender_name,
                    sender_id,
                    sender_person_id,
                    eff_owner,
                    eff_scope,
                    eff_kind,
                    content,
                    media_url,
                    media_mime,
                    asr_confidence,
                    eff_sent,
                ),
            )
            row = cur.fetchone()
            return int(row[0]) if row else None

    def update_archived_message_replacement(
        self,
        *,
        external_event_id: str,
        content: str,
        kind: str | None = None,
        asr_confidence: float | None = None,
        media_url: str | None = None,
        media_mime: str | None = None,
        remote_msg_id: str | None = None,
    ) -> int | None:
        """Apply a Matrix `m.replace` edit / async media backfill onto the original message row WITHOUT altering `sent_at`."""
        eid = (external_event_id or "").strip()
        rmid = (remote_msg_id or "").strip() or None
        if (not eid and not rmid) or not (content or "").strip():
            return None
        chash = message_content_hash(content) or None
        eff_kind = None
        if kind is not None:
            rk = str(kind).strip().lower()
            eff_kind = rk if rk in ("text", "voice", "image", "video", "file") else "text"
        with self._tx() as cur:
            cur.execute(
                """
                UPDATE messages_archive
                SET content = %s,
                    content_hash = COALESCE(%s, content_hash),
                    kind = COALESCE(%s, kind),
                    asr_confidence = COALESCE(%s, asr_confidence),
                    media_url = COALESCE(%s, media_url),
                    media_mime = COALESCE(%s, media_mime)
                WHERE external_event_id = %s OR (%s IS NOT NULL AND remote_msg_id = %s)
                RETURNING msg_id
                """,
                (content, chash, eff_kind, asr_confidence, media_url, media_mime, eid, rmid, rmid),
            )
            row = cur.fetchone()
            return int(row[0]) if row else None

    def get_archived_message_media(self, msg_id: int, *, include_vaults: bool = False) -> dict[str, Any] | None:
        """Fetch media metadata for a chat message while strictly enforcing vault isolation."""
        with self._tx() as cur:
            cur.execute(
                """
                SELECT msg_id, platform, owner_user_id, scope, flags, kind,
                       media_url, media_mime, chat_name, sender_name, content, sent_at
                FROM messages_archive
                WHERE msg_id = %s
                """,
                (int(msg_id),),
            )
            r = cur.fetchone()
        if r is None:
            return None
        scope = str(r[3] or "HOUSEHOLD")
        flags = list(r[4] or [])
        if not include_vaults and (scope.startswith("PRIVATE:") or "SECRET" in flags):
            raise PermissionError("Dostęp do zdjęcia w sejfie osobistym jest zablokowany (wymagany tryb DEBUG)")
        return {
            "msg_id": int(r[0]),
            "platform": str(r[1]),
            "owner_user_id": str(r[2] or "przemek"),
            "scope": scope,
            "flags": flags,
            "kind": str(r[5]),
            "media_url": str(r[6] or "") or None,
            "media_mime": str(r[7] or "") or None,
            "chat_name": str(r[8] or ""),
            "sender_name": str(r[9] or ""),
            "content": str(r[10] or ""),
            "sent_at": r[11].isoformat() if r[11] else None,
        }

    def backfill_archived_media_urls(self) -> dict[str, int]:
        """Populate `messages_archive.media_url` & `media_mime` for existing image rows from local Synapse `event_json`."""
        stats = {"checked_images": 0, "updated": 0, "from_direct": 0, "from_m_replace": 0}
        with self._tx() as cur:
            cur.execute(
                """
                SELECT msg_id, external_event_id
                FROM messages_archive
                WHERE kind = 'image' AND (media_url IS NULL OR media_url = '')
                """
            )
            missing = [(int(r[0]), str(r[1])) for r in cur.fetchall() if r[1]]
        stats["checked_images"] = len(missing)
        if not missing:
            return stats
        eids = [eid for _, eid in missing]
        found: dict[str, tuple[str, str | None, str]] = {}  # eid -> (url, mime, source)
        conn_syn = None
        try:
            conn_syn = self._connect_sibling_db("synapse")
            with conn_syn.cursor() as cs:
                # 1. Direct image events
                cs.execute(
                    """
                    SELECT ej.event_id,
                           ej.json::jsonb->'content'->>'url',
                           ej.json::jsonb->'content'->'info'->>'mimetype'
                    FROM event_json ej
                    WHERE ej.event_id = ANY(%s)
                      AND ej.json::jsonb->'content'->>'url' LIKE 'mxc://%%'
                    """,
                    (eids,),
                )
                for eid, url, mime in cs.fetchall():
                    if eid and url:
                        found[str(eid)] = (str(url), str(mime) if mime else None, "direct")
                # 2. Async media backfill `m.replace` events targeting original image events (latest wins)
                cs.execute(
                    """
                    SELECT DISTINCT ON (ej.json::jsonb->'content'->'m.relates_to'->>'event_id')
                           ej.json::jsonb->'content'->'m.relates_to'->>'event_id' AS target_id,
                           COALESCE(
                               NULLIF(ej.json::jsonb->'content'->'m.new_content'->>'url', ''),
                               NULLIF(ej.json::jsonb->'content'->>'url', '')
                           ) AS mxc_url,
                           COALESCE(
                               ej.json::jsonb->'content'->'m.new_content'->'info'->>'mimetype',
                               ej.json::jsonb->'content'->'info'->>'mimetype'
                           ) AS mime
                    FROM event_json ej
                    JOIN events e ON e.event_id = ej.event_id
                    WHERE ej.json::jsonb->'content'->'m.relates_to'->>'rel_type' = 'm.replace'
                      AND ej.json::jsonb->'content'->'m.relates_to'->>'event_id' = ANY(%s)
                      AND COALESCE(
                              NULLIF(ej.json::jsonb->'content'->'m.new_content'->>'url', ''),
                              NULLIF(ej.json::jsonb->'content'->>'url', '')
                          ) LIKE 'mxc://%%'
                    ORDER BY ej.json::jsonb->'content'->'m.relates_to'->>'event_id', e.origin_server_ts DESC
                    """,
                    (eids,),
                )
                for tid, url, mime in cs.fetchall():
                    if tid and url:
                        found[str(tid)] = (str(url), str(mime) if mime else None, "m_replace")
        except Exception as exc:
            log.debug("Could not backfill media URLs from synapse: %s", exc)
        finally:
            if conn_syn is not None:
                try:
                    conn_syn.close()
                except Exception:
                    pass
        if found:
            with self._tx() as cur:
                for mid, eid in missing:
                    hit = found.get(eid)
                    if not hit:
                        continue
                    url, mime, src = hit
                    cur.execute(
                        "UPDATE messages_archive SET media_url = %s, media_mime = COALESCE(%s, media_mime) WHERE msg_id = %s",
                        (url, mime, mid),
                    )
                    if cur.rowcount > 0:
                        stats["updated"] += 1
                        if src == "direct":
                            stats["from_direct"] += 1
                        else:
                            stats["from_m_replace"] += 1
        return stats

    def _load_bridge_message_ts_map(self, platform: str) -> dict[str, dt.datetime]:
        """Read-only 60s-cached `{mxid: native_sent_at_utc}` map from `mautrix_whatsapp.message` / `mautrix_meta.message`."""
        pl = (platform or "").strip().lower()
        dbname = "mautrix_whatsapp" if pl == "whatsapp" else ("mautrix_meta" if pl == "messenger" else "")
        if not dbname:
            return {}
        now_m = time.monotonic()
        cached = self._bridge_ts_cache.get(dbname)
        if cached is not None and (now_m - cached[0]) < 60.0:
            return cached[1]
        out: dict[str, dt.datetime] = {}
        conn = None
        try:
            conn = self._connect_sibling_db(dbname)
            with conn.cursor() as cur:
                cur.execute("SELECT mxid, timestamp FROM message WHERE mxid IS NOT NULL AND timestamp IS NOT NULL")
                for mxid, raw_ts in cur.fetchall():
                    if not mxid or not raw_ts:
                        continue
                    v = float(raw_ts)
                    secs = v / 1e9 if v > 1e16 else (v / 1e6 if v > 1e14 else (v / 1e3 if v > 1e11 else v))
                    try:
                        out[str(mxid)] = dt.datetime.fromtimestamp(secs, tz=dt.timezone.utc)
                    except (OverflowError, OSError, ValueError):
                        continue
        except Exception as exc:
            log.debug("Could not read native message timestamps from %s: %s", dbname, exc)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
        self._bridge_ts_cache[dbname] = (now_m, out)
        return out

    def lookup_bridge_message_timestamp(self, platform: str, external_event_id: str) -> dt.datetime | None:
        """Return native WhatsApp / Messenger sent_at UTC timestamp for a Matrix event ID if present in Mautrix DB."""
        if not external_event_id:
            return None
        return self._load_bridge_message_ts_map(platform).get(external_event_id)

    def repair_chat_message_timestamps(self) -> dict[str, Any]:
        """Idempotently repair chat message dates in PostgreSQL so every row carries its real message timestamp:

        1. Merges duplicate Matrix `m.replace` rows (async media downloads / edits stamped with import time)
           back onto their original event row while preserving the original `sent_at` (and updating digest links).
        2. Aligns all WhatsApp/Messenger `messages_archive.sent_at` rows with native `mautrix_*.message.timestamp`.
        3. Syncs `message_digests.source_latest_at` (auto-expiring stale >24h one-shot `action_today` digests).
        4. Syncs chat `memory_l2.updated_at` (`zone LIKE 'chat:%'`) to `MAX(messages_archive.sent_at)`.
        """
        stats: dict[str, int] = {
            "checked_messages": 0,
            "m_replace_merged_and_deleted": 0,
            "m_replace_retargeted": 0,
            "sent_at_aligned_to_native": 0,
            "digests_realigned": 0,
            "stale_digests_expired": 0,
            "l2_threads_realigned": 0,
        }
        # Invalidate cache to get fresh native timestamps from Mautrix bridges
        self._bridge_ts_cache.clear()
        native_maps = {
            "whatsapp": self._load_bridge_message_ts_map("whatsapp"),
            "messenger": self._load_bridge_message_ts_map("messenger"),
        }

        # Read all messages_archive event_ids first
        with self._tx() as cur:
            cur.execute(
                """
                SELECT msg_id, platform, external_event_id, kind, content, asr_confidence, sent_at, l2_session_id, compressed_to_l2
                FROM messages_archive
                WHERE platform IN ('whatsapp', 'messenger')
                """
            )
            all_rows = cur.fetchall()
        stats["checked_messages"] = len(all_rows)
        by_eid = {str(r[2]): r for r in all_rows if r[2]}

        # 1. Query Synapse (read-only) for any archived events that are `m.replace` edits / async media updates
        replace_links: list[tuple[str, str, dt.datetime | None, str | None]] = []
        if by_eid:
            conn_syn = None
            try:
                conn_syn = self._connect_sibling_db("synapse")
                with conn_syn.cursor() as cs:
                    cs.execute(
                        """
                        SELECT
                            e.event_id,
                            ej.json::jsonb->'content'->'m.relates_to'->>'event_id' AS target_id,
                            orig.origin_server_ts AS orig_ts_ms,
                            COALESCE(
                                ej.json::jsonb->'content'->'m.new_content'->>'body',
                                ej.json::jsonb->'content'->>'body'
                            ) AS new_body
                        FROM events e
                        JOIN event_json ej ON ej.event_id = e.event_id
                        LEFT JOIN events orig ON orig.event_id = ej.json::jsonb->'content'->'m.relates_to'->>'event_id'
                        WHERE e.event_id = ANY(%s)
                          AND ej.json::jsonb->'content'->'m.relates_to'->>'rel_type' = 'm.replace'
                        """,
                        (list(by_eid.keys()),),
                    )
                    for rep_eid, target_eid, orig_ts_ms, new_body in cs.fetchall():
                        if not rep_eid or not target_eid:
                            continue
                        orig_dt = (
                            dt.datetime.fromtimestamp(float(orig_ts_ms) / 1000.0, tz=dt.timezone.utc)
                            if orig_ts_ms
                            else None
                        )
                        replace_links.append((str(rep_eid), str(target_eid), orig_dt, str(new_body) if new_body else None))
            except Exception as exc:
                log.debug("Could not inspect synapse for m.replace repair: %s", exc)
            finally:
                if conn_syn is not None:
                    try:
                        conn_syn.close()
                    except Exception:
                        pass

        with self._tx() as cur:
            # 1a. Merge duplicate `m.replace` rows into their original event row (preserving original `sent_at`!)
            for rep_eid, target_eid, orig_dt, _new_body in replace_links:
                rep_row = by_eid.get(rep_eid)
                if rep_row is None:
                    continue
                rep_mid, plat, _, rep_kind, rep_content, rep_asr, _, rep_l2, rep_comp = rep_row
                orig_row = by_eid.get(target_eid)
                native_orig_dt = native_maps.get(str(plat), {}).get(target_eid) or orig_dt

                if orig_row is not None:
                    orig_mid, _, _, orig_kind, orig_content, orig_asr, orig_sent_at, orig_l2, orig_comp = orig_row
                    # Keep upgraded media kind / caption / transcript while NEVER overwriting `sent_at` with import time
                    better_kind = rep_kind if (rep_kind in ("image", "voice") and orig_kind == "text") else orig_kind
                    clean_rep_content = re.sub(r"^\*\s+", "", str(rep_content or "")).strip()
                    use_rep_content = (
                        (rep_kind in ("image", "voice") and orig_kind == "text")
                        or (clean_rep_content and len(clean_rep_content) > len(str(orig_content or "")))
                    )
                    new_content = clean_rep_content if use_rep_content else orig_content
                    new_asr = rep_asr if rep_asr is not None else orig_asr
                    new_l2 = orig_l2 or rep_l2
                    new_comp = bool(orig_comp or rep_comp)
                    eff_orig_ts = native_orig_dt or orig_sent_at
                    cur.execute(
                        """
                        UPDATE messages_archive
                        SET kind = %s,
                            content = %s,
                            asr_confidence = %s,
                            sent_at = %s,
                            l2_session_id = %s,
                            compressed_to_l2 = %s
                        WHERE msg_id = %s
                        """,
                        (better_kind, new_content, new_asr, eff_orig_ts, new_l2, new_comp, int(orig_mid)),
                    )
                    # Repoint any message_digests.source_msg_ids references from duplicate -> original msg_id
                    cur.execute(
                        """
                        UPDATE message_digests
                        SET source_msg_ids = ARRAY(
                            SELECT DISTINCT x FROM unnest(array_replace(source_msg_ids, %s::bigint, %s::bigint)) AS x
                        )
                        WHERE %s::bigint = ANY(source_msg_ids)
                        """,
                        (int(rep_mid), int(orig_mid), int(rep_mid)),
                    )
                    cur.execute("DELETE FROM messages_archive WHERE msg_id = %s", (int(rep_mid),))
                    by_eid.pop(rep_eid, None)
                    stats["m_replace_merged_and_deleted"] += 1
                elif native_orig_dt is not None:
                    # Original placeholder was not archived; retarget this row to original event_id + true sent_at
                    cur.execute(
                        """
                        UPDATE messages_archive
                        SET external_event_id = %s,
                            sent_at = %s
                        WHERE msg_id = %s
                        """,
                        (target_eid, native_orig_dt, int(rep_mid)),
                    )
                    by_eid.pop(rep_eid, None)
                    stats["m_replace_retargeted"] += 1

            # 2. Align all remaining WA / Messenger messages to native Mautrix bridge timestamps when differing > 5s
            for eid, row in list(by_eid.items()):
                mid, plat, _, _, _, _, sent_at, _, _ = row
                native_ts = native_maps.get(str(plat), {}).get(eid)
                if native_ts is None or sent_at is None:
                    continue
                if abs((sent_at - native_ts).total_seconds()) > 5.0:
                    cur.execute(
                        "UPDATE messages_archive SET sent_at = %s WHERE msg_id = %s",
                        (native_ts, int(mid)),
                    )
                    stats["sent_at_aligned_to_native"] += 1

            # 3. Realign `message_digests.source_latest_at` to true MAX(sent_at) of source_msg_ids
            #    and auto-expire stale (>24h) one-shot `action_today` digests that were inflated by m.replace dates
            cur.execute(
                """
                WITH real_latest AS (
                    SELECT d.digest_id, MAX(m.sent_at) AS max_sent_at
                    FROM message_digests d
                    JOIN messages_archive m ON m.msg_id = ANY(d.source_msg_ids)
                    GROUP BY d.digest_id
                )
                UPDATE message_digests d
                SET source_latest_at = rl.max_sent_at
                FROM real_latest rl
                WHERE d.digest_id = rl.digest_id
                  AND (d.source_latest_at IS NULL OR ABS(EXTRACT(EPOCH FROM (d.source_latest_at - rl.max_sent_at))) > 5)
                """
            )
            stats["digests_realigned"] = int(cur.rowcount)

            cur.execute(
                """
                UPDATE message_digests
                SET status = 'expired',
                    expires_at = source_latest_at + INTERVAL '24 hours'
                WHERE action_today = TRUE
                  AND status = 'active'
                  AND COALESCE(recurrence, 'none') = 'none'
                  AND source_latest_at IS NOT NULL
                  AND source_latest_at < NOW() - INTERVAL '24 hours'
                """
            )
            stats["stale_digests_expired"] = int(cur.rowcount)

            # 4. Realign chat `memory_l2.updated_at` to true MAX(sent_at) of their linked messages
            cur.execute(
                """
                WITH real_l2 AS (
                    SELECT l2_session_id, MAX(sent_at) AS max_sent_at
                    FROM messages_archive
                    WHERE l2_session_id IS NOT NULL
                    GROUP BY l2_session_id
                )
                UPDATE memory_l2 l2
                SET updated_at = rl.max_sent_at
                FROM real_l2 rl
                WHERE l2.session_id = rl.l2_session_id
                  AND l2.zone LIKE 'chat:%%'
                  AND ABS(EXTRACT(EPOCH FROM (l2.updated_at - rl.max_sent_at))) > 5
                """
            )
            stats["l2_threads_realigned"] = int(cur.rowcount)

        return stats

    def search_archived_messages(
        self,
        query: str,
        *,
        platform: str | None = None,
        owner_user_id: str | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """Full-text search over STRICT_LOCAL messages_archive (never forwarded raw to Gemini)."""
        q = (query or "").strip()
        if not q:
            return []
        tokens = _extract_search_tokens(q)
        fts_q = " ".join(tokens) if tokens else q
        clauses = ["search_tsv @@ plainto_tsquery('simple', %s)"]
        params: list[Any] = [fts_q]
        if platform:
            clauses.append("platform = %s")
            params.append(platform)
        if owner_user_id:
            clauses.append("owner_user_id = %s")
            params.append(owner_user_id)
        where = " AND ".join(clauses)
        params.extend([fts_q, int(limit)])
        with self._tx() as cur:
            cur.execute(
                f"""
                SELECT msg_id, platform, chat_id, chat_name, is_group, sender_name,
                       owner_user_id, kind, content, asr_confidence, sent_at
                FROM messages_archive
                WHERE {where}
                ORDER BY ts_rank(search_tsv, plainto_tsquery('simple', %s)) DESC, sent_at DESC
                LIMIT %s
                """,
                tuple(params),
            )
            rows = cur.fetchall()
            if not rows and tokens:
                # Word-start Polish inflection fallback (multi-token coverage when >=2 content tokens)
                sel_tokens = tokens[:4]
                min_hits = 2 if len(sel_tokens) >= 2 else 1
                if len(sel_tokens) >= 2 or len(sel_tokens[0]) >= 5 or platform is not None:
                    score_terms: list[str] = []
                    score_params: list[Any] = []
                    for tok in sel_tokens:
                        pat = rf"\m{_polish_word_stem(tok)}"
                        score_terms.append(
                            "(CASE WHEN (content ~* %s OR chat_name ~* %s OR sender_name ~* %s) THEN 1 ELSE 0 END)"
                        )
                        score_params.extend([pat, pat, pat])
                    score_expr = " + ".join(score_terms)
                    fb_clauses = [f"({score_expr}) >= %s"]
                    fb_params: list[Any] = [*score_params, min_hits]
                    if platform:
                        fb_clauses.append("platform = %s")
                        fb_params.append(platform)
                    if owner_user_id:
                        fb_clauses.append("owner_user_id = %s")
                        fb_params.append(owner_user_id)
                    cur.execute(
                        f"""
                        SELECT msg_id, platform, chat_id, chat_name, is_group, sender_name,
                               owner_user_id, kind, content, asr_confidence, sent_at
                        FROM messages_archive
                        WHERE {' AND '.join(fb_clauses)}
                        ORDER BY ({score_expr}) DESC, sent_at DESC
                        LIMIT %s
                        """,
                        (*fb_params, *score_params, int(limit)),
                    )
                    rows = cur.fetchall()
            return [
                {
                    "msg_id": int(r[0]),
                    "platform": r[1],
                    "chat_id": r[2],
                    "chat_name": r[3],
                    "is_group": bool(r[4]),
                    "sender_name": r[5],
                    "owner_user_id": r[6],
                    "kind": r[7],
                    "content": r[8],
                    "asr_confidence": float(r[9]) if r[9] is not None else None,
                    "sent_at": r[10].isoformat() if r[10] else "",
                }
                for r in rows
            ]

    def save_message_digest(
        self,
        *,
        platform: str,
        chat_id: str,
        chat_name: str,
        owner_user_id: str,
        summary: str,
        action_today: bool = False,
        urgency: str = "low",
        deadline: str | None = None,
        source_msg_ids: list[int] | None = None,
        scope: str = "HOUSEHOLD",
        status: str = "active",
        recurrence: str = "none",
        expires_at: dt.datetime | None = None,
        source_latest_at: dt.datetime | None = None,
        is_group: bool | None = None,
    ) -> int:
        st = status if status in ("active", "done", "dismissed", "expired", "snoozed") else "active"
        rec = recurrence if recurrence in ("none", "daily", "weekly", "monthly", "yearly") else "none"
        eff_exp = expires_at
        if eff_exp is None and action_today and rec == "none" and st == "active":
            anchor = source_latest_at or dt.datetime.now(dt.timezone.utc)
            eff_exp = anchor + dt.timedelta(hours=24)
        with self._tx() as cur:
            cur.execute(
                """
                INSERT INTO message_digests (
                    platform, chat_id, chat_name, is_group, owner_user_id, scope,
                    action_today, urgency, summary, deadline, source_msg_ids,
                    status, recurrence, expires_at, source_latest_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING digest_id
                """,
                (
                    platform,
                    chat_id,
                    chat_name,
                    is_group,
                    owner_user_id,
                    scope,
                    bool(action_today),
                    urgency,
                    summary,
                    deadline,
                    [int(x) for x in (source_msg_ids or [])],
                    st,
                    rec,
                    eff_exp,
                    source_latest_at,
                ),
            )
            return int(cur.fetchone()[0])

    def recent_message_digests(
        self,
        *,
        owner_user_id: str | None = None,
        action_today_only: bool = False,
        hours: int | None = None,
        days: int | None = None,
        platform: str | None = None,
        allowed_scopes: Sequence[str] | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        eff_hours = int(hours) if hours is not None else (int(days) * 24 if days is not None else 24)
        scopes = [str(s) for s in (allowed_scopes if allowed_scopes is not None else ("HOUSEHOLD",)) if s]
        if not scopes:
            return []
        clauses = [
            "scope = ANY(%s)",
            "COALESCE(source_latest_at, created_at) >= NOW() - (%s * INTERVAL '1 hour')",
        ]
        params: list[Any] = [scopes, eff_hours]
        if owner_user_id:
            clauses.append("owner_user_id = %s")
            params.append(owner_user_id)
        if action_today_only:
            clauses.append(
                "action_today = TRUE AND status = 'active' "
                "AND (recurrence <> 'none' OR expires_at IS NULL OR expires_at >= NOW()) "
                "AND (snoozed_until IS NULL OR snoozed_until <= NOW())"
            )
        if platform in ("whatsapp", "messenger", "signal"):
            clauses.append("platform = %s")
            params.append(platform)
        params.append(max(1, min(int(limit), 50)))
        with self._tx() as cur:
            cur.execute(
                f"""
                SELECT digest_id, platform, chat_id, chat_name, owner_user_id,
                       action_today, urgency, summary, deadline, created_at, scope,
                       status, recurrence, expires_at, source_latest_at
                FROM message_digests
                WHERE {' AND '.join(clauses)}
                ORDER BY action_today DESC, COALESCE(source_latest_at, created_at) DESC
                LIMIT %s
                """,
                tuple(params),
            )
            return [
                {
                    "digest_id": int(r[0]),
                    "platform": r[1],
                    "chat_id": r[2],
                    "chat_name": r[3],
                    "owner_user_id": r[4],
                    "action_today": bool(r[5]),
                    "urgency": r[6],
                    "summary": r[7],
                    "deadline": r[8],
                    "created_at": r[9].isoformat() if r[9] else "",
                    "scope": str(r[10] or "HOUSEHOLD"),
                    "status": str(r[11] or "active"),
                    "recurrence": str(r[12] or "none"),
                    "expires_at": r[13].isoformat() if r[13] else None,
                    "source_latest_at": r[14].isoformat() if r[14] else None,
                }
                for r in cur.fetchall()
            ]

    # --- Resident Phone/LID Resolution & Per-Chat Vault Scope Classification ---

    def _connect_sibling_db(self, dbname: str):
        import psycopg2  # noqa: PLC0415

        dsn = re.sub(r"/[^/?]+(\?|$)", f"/{dbname}\\1", self.dsn)
        conn = psycopg2.connect(dsn, connect_timeout=2)
        conn.set_session(readonly=True, autocommit=True)
        return conn

    def load_resident_bridge_identifiers(
        self,
        resident_phones: Mapping[str, str],
        *,
        force_refresh: bool = False,
    ) -> dict[str, set[str]]:
        """Map Przemek/Marta phones, WhatsApp LIDs, AND Messenger IDs/names from `persons` + `.env` (cached 60s)."""
        key = tuple(sorted((str(k).strip().lower(), str(v or "").strip()) for k, v in (resident_phones or {}).items()))
        now = time.monotonic()
        cached = getattr(self, "_res_bridge_cache", None)
        if not force_refresh and cached is not None and cached[0] == key and (now - float(cached[1])) < 60.0:
            return {k: set(v) for k, v in cached[2].items()}

        out: dict[str, set[str]] = {"przemek": {"@przemek:"}, "marta": {"@marta:"}}
        pn_to_owner: dict[str, str] = {}

        # 1. Start from env fallback
        for owner in ("przemek", "marta"):
            digits = phone_digits(resident_phones.get(owner))
            if digits:
                out[owner].add(digits)
                pn_to_owner[digits] = owner
                if len(digits) > 9:
                    out[owner].add(digits[-9:])

        # 2. Enrich with canonical `persons` directory (phones, whatsapp_ids, messenger_ids, messenger_names!)
        try:
            reg = self.load_persons()
            for owner in ("przemek", "marta"):
                p = reg.get(owner)
                if p is None:
                    continue
                for ph in p.all_phones():
                    digits = phone_digits(ph)
                    if digits:
                        out[owner].add(digits)
                        pn_to_owner[digits] = owner
                        if len(digits) > 9:
                            out[owner].add(digits[-9:])
                for wid in p.whatsapp_ids:
                    out[owner].add(wid)
                    if wid.startswith("lid-"):
                        out[owner].add(wid[4:])
                    else:
                        out[owner].add(f"lid-{wid}")
                for fid in p.messenger_ids:
                    out[owner].add(fid)
                    out[owner].add(f"facebook_{fid}")
                    out[owner].add(f"@facebook_{fid}:")
                for mname in p.messenger_names:
                    if mname:
                        out[owner].add(mname.lower())
        except Exception as exc:
            log.debug("Could not enrich resident bridge identifiers from persons table: %s", exc)

        if not pn_to_owner:
            self._res_bridge_cache = (key, time.monotonic(), {k: set(v) for k, v in out.items()})
            return out

        conn = None
        try:
            conn = self._connect_sibling_db("mautrix_whatsapp")
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT lid, pn FROM whatsmeow_lid_map WHERE pn = ANY(%s)",
                    (list(pn_to_owner.keys()),),
                )
                for lid, pn in cur.fetchall():
                    owner = pn_to_owner.get(str(pn or ""))
                    lid_s = str(lid or "").strip()
                    if owner and lid_s:
                        out[owner].add(lid_s)
                        out[owner].add(f"lid-{lid_s}")
        except Exception as exc:
            log.debug("Could not read whatsmeow_lid_map for resident identifiers: %s", exc)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
        self._res_bridge_cache = (key, time.monotonic(), {k: set(v) for k, v in out.items()})
        return out

    def deduplicate_archived_messages(self, resident_phones: Mapping[str, str] | None = None) -> dict[str, int]:
        """Retroactively backfill `canonical_chat_id`, `remote_msg_id`, `content_hash`, `seen_by_owners`
        and merge any duplicate messages ingested from multiple paired accounts (WhatsApp / Messenger / Signal)."""
        from .message_bridges import resolve_chat_scope  # noqa: PLC0415

        self._bridge_ident_cache.clear()
        res_ids = self.load_resident_bridge_identifiers(resident_phones or {}) if resident_phones is not None else None
        stats = {
            "checked": 0,
            "identities_backfilled": 0,
            "duplicates_merged_remote_id": 0,
            "duplicates_merged_content_hash": 0,
            "chats_promoted_household": 0,
        }
        with self._tx() as cur:
            cur.execute(
                """
                SELECT msg_id, platform, external_event_id, chat_id, canonical_chat_id, remote_msg_id,
                       content_hash, seen_by_owners, chat_name, is_group, owner_user_id, scope,
                       sender_name, sender_id, sender_person_id, content, media_url, media_mime,
                       l2_session_id, compressed_to_l2, sent_at
                FROM messages_archive
                ORDER BY msg_id ASC
                """
            )
            rows = cur.fetchall()
        stats["checked"] = len(rows)

        # 1. Compute canonical identity, authoritative is_group & content_hash for all rows
        updates: list[tuple[Any, ...]] = []
        for r in rows:
            (
                mid, plat, eid, cid, canon_cid, rmid, chash, seen_arr, cname, is_grp, owner, scope,
                _sname, _sid, _spid, content, *_rest
            ) = r
            eff_owner = str(owner or "przemek").strip().lower()
            eff_seen = sorted({str(x).lower() for x in (seen_arr or []) if x} | {eff_owner})
            eff_hash = chash or message_content_hash(str(content or "")) or None
            eff_canon = canon_cid
            eff_rmid = rmid
            eff_is_grp = bool(is_grp)
            if plat in ("whatsapp", "messenger"):
                ident = self.lookup_bridge_event_identity(
                    str(plat),
                    event_id=str(eid or ""),
                    room_id=str(cid or ""),
                    owner_user_id=eff_owner,
                    is_spouse_dm=False,
                )
                if ident.get("is_group") is not None:
                    eff_is_grp = bool(ident["is_group"])
                # Detect spouse 1:1 DM via authoritative is_group=False + resident phone/LID/name match
                if not eff_is_grp:
                    dm_members = [f"@{eff_owner}:alfred.local"]
                    if ident.get("remote_chat_id"):
                        dm_members.append(str(ident["remote_chat_id"]))
                    is_spouse_dm = (
                        str(scope) == "HOUSEHOLD"
                        or (
                            res_ids is not None
                            and resolve_chat_scope(
                                owner_user_id=eff_owner,
                                member_ids=dm_members,
                                chat_name=str(cname or ""),
                                is_group=False,
                                resident_identifiers=res_ids,
                            )
                            == "HOUSEHOLD"
                        )
                    )
                    if is_spouse_dm:
                        eff_canon = f"dm:{plat}:marta+przemek"
                if not eff_canon:
                    eff_canon = ident["canonical_chat_id"] or str(cid)
                eff_rmid = eff_rmid or ident["remote_msg_id"]
            elif not eff_canon:
                eff_canon = str(cid)
            if (
                eff_canon != canon_cid
                or eff_rmid != rmid
                or eff_hash != chash
                or eff_seen != list(seen_arr or [])
                or eff_is_grp != bool(is_grp)
            ):
                updates.append((eff_canon, eff_rmid, eff_hash, eff_seen, eff_is_grp, int(mid)))

        def _merge_dup_into_keeper(cur, keeper_id: int, dup_id: int, dup_row: tuple[Any, ...]) -> None:
            (
                _dmid, _dplat, _deid, _dcid, _dcanon, _drmid, _dhash, dseen, _dcname, _dgrp, downer,
                _dscope, _dsname, dsid, dspid, _dcontent, dmedia, dmime, dl2, dcomp, _dsent
            ) = dup_row
            cur.execute("SELECT seen_by_owners FROM messages_archive WHERE msg_id = %s", (keeper_id,))
            kr = cur.fetchone()
            if kr is None:
                return
            merged_seen = sorted(
                {str(x).lower() for x in (kr[0] or []) if x}
                | {str(x).lower() for x in (dseen or []) if x}
                | {str(downer or "przemek").lower()}
            )
            cur.execute(
                """
                UPDATE messages_archive
                SET seen_by_owners = %s,
                    media_url = COALESCE(media_url, %s),
                    media_mime = COALESCE(media_mime, %s),
                    sender_id = COALESCE(sender_id, %s),
                    sender_person_id = COALESCE(sender_person_id, %s),
                    l2_session_id = COALESCE(l2_session_id, %s),
                    compressed_to_l2 = (compressed_to_l2 OR %s)
                WHERE msg_id = %s
                """,
                (merged_seen, dmedia, dmime, dsid, dspid, dl2, bool(dcomp), keeper_id),
            )
            cur.execute(
                """
                UPDATE message_digests
                SET source_msg_ids = ARRAY(
                    SELECT DISTINCT x FROM unnest(array_replace(source_msg_ids, %s::bigint, %s::bigint)) AS x
                )
                WHERE %s::bigint = ANY(source_msg_ids)
                """,
                (dup_id, keeper_id, dup_id),
            )
            cur.execute("DELETE FROM messages_archive WHERE msg_id = %s", (dup_id,))

        with self._tx() as cur:
            # First detect & merge remote_msg_id collisions BEFORE writing unique remote_msg_id values!
            # Seed with rows that already have remote_msg_id persisted so partial backfills never collide.
            seen_remote: dict[tuple[str, str], int] = {}
            for r in rows:
                if r[5]:
                    rk_existing = (str(r[1]), str(r[5]))
                    if rk_existing not in seen_remote:
                        seen_remote[rk_existing] = int(r[0])
            by_mid = {int(r[0]): r for r in rows}
            for eff_canon, eff_rmid, eff_hash, eff_seen, eff_is_grp, mid in updates:
                r = by_mid[mid]
                plat = str(r[1])
                if eff_rmid:
                    rk = (plat, eff_rmid)
                    if rk in seen_remote and seen_remote[rk] != mid:
                        _merge_dup_into_keeper(cur, seen_remote[rk], mid, r)
                        stats["duplicates_merged_remote_id"] += 1
                        continue
                    seen_remote[rk] = mid
                cur.execute(
                    """
                    UPDATE messages_archive
                    SET canonical_chat_id = %s,
                        remote_msg_id = %s,
                        content_hash = %s,
                        seen_by_owners = %s,
                        is_group = %s
                    WHERE msg_id = %s
                    """,
                    (eff_canon, eff_rmid, eff_hash, eff_seen, eff_is_grp, mid),
                )
                stats["identities_backfilled"] += 1

            # 2. Merge remaining CROSS-PAIRING duplicates by (platform, canonical_chat_id, content_hash, ±65s, same sender)
            # Guardrails:
            # - NEVER collapse two messages from the SAME resident owner (photo bursts / repeated "Ok").
            # - NEVER collapse two messages with DIFFERENT non-NULL remote_msg_ids or DIFFERENT media_urls.
            cur.execute(
                """
                SELECT msg_id, platform, external_event_id, chat_id, COALESCE(canonical_chat_id, chat_id),
                       remote_msg_id, content_hash, seen_by_owners, chat_name, is_group, owner_user_id, scope,
                       sender_name, sender_id, sender_person_id, content, media_url, media_mime,
                       l2_session_id, compressed_to_l2, sent_at
                FROM messages_archive
                WHERE content_hash IS NOT NULL AND content_hash <> ''
                ORDER BY platform, COALESCE(canonical_chat_id, chat_id), content_hash, sent_at ASC, msg_id ASC
                """
            )
            grouped_rows = cur.fetchall()
            # Keepers per key: list of [msg_id, sent_at, set(seen_owners), remote_msg_id, media_url]
            keepers_by_key: dict[tuple[str, str, str, str], list[list[Any]]] = {}
            for r in grouped_rows:
                mid = int(r[0])
                plat, canon_cid, rmid, chash = str(r[1]), str(r[4]), (str(r[5]) if r[5] else None), str(r[6])
                row_owner = str(r[10] or "przemek").strip().lower()
                row_seen = {str(x).lower() for x in (r[7] or []) if x} | {row_owner}
                row_media = str(r[16] or "") or None
                sender_key = (str(r[14] or "") or strip_bridge_suffix(str(r[12] or ""))).strip().lower()
                sent_at = r[20]
                if not sent_at:
                    continue
                k = (plat, canon_cid, chash, sender_key)
                cands = keepers_by_key.setdefault(k, [])
                matched_keeper: list[Any] | None = None
                for kc in cands:
                    k_mid, k_ts, k_seen, k_rmid, k_media = kc
                    if abs((sent_at - k_ts).total_seconds()) > 65.0:
                        continue
                    # Strict cross-pairing check: must be observed by a DIFFERENT owner not yet on the keeper
                    if not (row_seen - k_seen):
                        continue
                    # Never merge two distinct platform stanza IDs or distinct media attachments
                    if rmid and k_rmid and rmid != k_rmid:
                        continue
                    if row_media and k_media and row_media != k_media:
                        continue
                    matched_keeper = kc
                    break
                if matched_keeper is not None:
                    _merge_dup_into_keeper(cur, int(matched_keeper[0]), mid, r)
                    matched_keeper[2].update(row_seen)
                    if not matched_keeper[3] and rmid:
                        matched_keeper[3] = rmid
                    if not matched_keeper[4] and row_media:
                        matched_keeper[4] = row_media
                    stats["duplicates_merged_content_hash"] += 1
                else:
                    cands.append([mid, sent_at, set(row_seen), rmid, row_media])

            # 3. Promote any canonical chat observed by BOTH Przemek and Marta to HOUSEHOLD (unless manually locked)
            cur.execute(
                """
                SELECT platform,
                       COALESCE(canonical_chat_id, chat_id) AS canon_cid,
                       ARRAY_AGG(DISTINCT chat_id) AS room_ids
                FROM messages_archive
                GROUP BY 1, 2
                HAVING ('przemek' = ANY(ARRAY_AGG(DISTINCT owner_user_id)) OR BOOL_OR('przemek' = ANY(seen_by_owners)))
                   AND ('marta' = ANY(ARRAY_AGG(DISTINCT owner_user_id)) OR BOOL_OR('marta' = ANY(seen_by_owners)))
                   AND BOOL_OR(scope LIKE 'PRIVATE:%%')
                """
            )
            for plat, canon_cid, room_ids in cur.fetchall():
                rids = [str(x) for x in (room_ids or []) if x]
                cur.execute(
                    "SELECT scope FROM chat_scope_overrides WHERE platform = %s AND (chat_id = %s OR chat_id = ANY(%s)) LIMIT 1",
                    (plat, canon_cid, rids),
                )
                if cur.fetchone() is not None:
                    continue
                cur.execute(
                    """
                    UPDATE messages_archive SET scope = 'HOUSEHOLD'
                    WHERE platform = %s AND COALESCE(canonical_chat_id, chat_id) = %s
                    """,
                    (plat, canon_cid),
                )
                if cur.rowcount > 0:
                    stats["chats_promoted_household"] += 1
                    cur.execute(
                        "UPDATE message_digests SET scope = 'HOUSEHOLD' WHERE platform = %s AND (chat_id = %s OR chat_id = ANY(%s))",
                        (plat, canon_cid, rids),
                    )
                    cur.execute(
                        """
                        UPDATE memory_l2 SET scope = 'HOUSEHOLD'
                        WHERE session_id IN (
                            SELECT DISTINCT l2_session_id FROM messages_archive
                            WHERE platform = %s AND COALESCE(canonical_chat_id, chat_id) = %s
                              AND l2_session_id IS NOT NULL
                        )
                        """,
                        (plat, canon_cid),
                    )
        return stats

    @staticmethod
    def _normalize_ignored_chat_name(name: str | None) -> str:
        s = str(name or "").strip()
        if not s:
            return ""
        s = re.sub(r"^signal\s*:\s*", "", s, flags=re.IGNORECASE)
        s = re.sub(r"\s*\((?:WA|FB|Signal)\)\s*$", "", s, flags=re.IGNORECASE)
        return re.sub(r"\s+", " ", s).strip().lower()

    def _is_chat_ignored_cur(
        self,
        cur: Any,
        *,
        platform: str,
        chat_id: str = "",
        canonical_chat_id: str | None = None,
        room_id: str | None = None,
        remote_id: str | None = None,
        chat_name: str = "",
    ) -> bool:
        plat = (platform or "").strip().lower()
        if plat not in ("signal", "whatsapp", "messenger"):
            return False
        raw_cands = [chat_id, canonical_chat_id, room_id, remote_id]
        cids: list[str] = []
        for x in raw_cands:
            sx = str(x or "").strip()
            if sx and sx not in cids:
                cids.append(sx)
        if remote_id and str(remote_id).strip():
            pref = f"{plat}:{str(remote_id).strip()}"
            if pref not in cids:
                cids.append(pref)
            if plat == "signal":
                sg = f"signal:group:{str(remote_id).strip()}"
                if sg not in cids:
                    cids.append(sg)
        norm_name = self._normalize_ignored_chat_name(chat_name)
        phone_tails: list[str] = []
        if plat == "signal":
            for x in cids:
                digs = re.sub(r"\D+", "", x)
                if len(digs) >= 9 and digs[-9:] not in phone_tails:
                    phone_tails.append(digs[-9:])
        try:
            if cids:
                cur.execute(
                    """
                    SELECT 1 FROM ignored_chats
                    WHERE platform = %s
                      AND (
                        chat_id = ANY(%s)
                        OR canonical_chat_id = ANY(%s)
                        OR room_id = ANY(%s)
                      )
                    LIMIT 1
                    """,
                    (plat, cids, cids, cids),
                )
                if cur.fetchone() is not None:
                    return True
            if phone_tails:
                like_pats = [f"%{t}" for t in phone_tails]
                cur.execute(
                    """
                    SELECT 1 FROM ignored_chats
                    WHERE platform = 'signal'
                      AND is_group = FALSE
                      AND (chat_id LIKE ANY(%s) OR COALESCE(canonical_chat_id, '') LIKE ANY(%s))
                    LIMIT 1
                    """,
                    (like_pats, like_pats),
                )
                if cur.fetchone() is not None:
                    return True
            if norm_name and len(norm_name) >= 2:
                cur.execute(
                    """
                    SELECT chat_name FROM ignored_chats
                    WHERE platform = %s AND chat_name <> ''
                    """,
                    (plat,),
                )
                for (ign_nm,) in cur.fetchall():
                    if self._normalize_ignored_chat_name(ign_nm) == norm_name:
                        return True
        except Exception:
            return False
        return False

    def is_chat_ignored(
        self,
        platform: str,
        *,
        chat_id: str = "",
        canonical_chat_id: str | None = None,
        room_id: str | None = None,
        remote_id: str | None = None,
        chat_name: str = "",
    ) -> bool:
        """Check whether a 1:1 or group chat on WhatsApp, Messenger, or Signal is on the ignore list."""
        with self._tx() as cur:
            return self._is_chat_ignored_cur(
                cur,
                platform=platform,
                chat_id=chat_id,
                canonical_chat_id=canonical_chat_id,
                room_id=room_id,
                remote_id=remote_id,
                chat_name=chat_name,
            )

    def list_ignored_chats(self, *, platform: str = "", chat_type: str = "all") -> list[dict[str, Any]]:
        """List all ignored 1:1 and group chats with counts of any remaining archived messages."""
        plat = (platform or "").strip().lower()
        ct = (chat_type or "all").strip().lower()
        clauses = ["TRUE"]
        params: list[Any] = []
        if plat in ("signal", "whatsapp", "messenger"):
            clauses.append("ic.platform = %s")
            params.append(plat)
        if ct == "group":
            clauses.append("ic.is_group = TRUE")
        elif ct == "dm":
            clauses.append("ic.is_group = FALSE")
        with self._tx() as cur:
            cur.execute(
                f"""
                SELECT ic.platform,
                       ic.chat_id,
                       ic.canonical_chat_id,
                       ic.room_id,
                       ic.chat_name,
                       ic.is_group,
                       ic.owner_user_id,
                       ic.reason,
                       ic.created_at,
                       (
                           SELECT COUNT(*) FROM messages_archive ma
                           WHERE ma.platform = ic.platform
                             AND (
                               ma.chat_id = ic.chat_id
                               OR COALESCE(ma.canonical_chat_id, ma.chat_id) = ic.chat_id
                               OR (ic.canonical_chat_id IS NOT NULL AND COALESCE(ma.canonical_chat_id, ma.chat_id) = ic.canonical_chat_id)
                               OR (ic.room_id IS NOT NULL AND ma.chat_id = ic.room_id)
                             )
                       ) AS remaining_msgs
                FROM ignored_chats ic
                WHERE {' AND '.join(clauses)}
                ORDER BY ic.created_at DESC, ic.platform, ic.chat_name
                """,
                tuple(params),
            )
            return [
                {
                    "platform": str(r[0]),
                    "chat_id": str(r[1]),
                    "canonical_chat_id": str(r[2]) if r[2] else None,
                    "room_id": str(r[3]) if r[3] else None,
                    "chat_name": str(r[4] or r[1]),
                    "is_group": bool(r[5]),
                    "chat_type": "group" if r[5] else "dm",
                    "owner_user_id": str(r[6] or ""),
                    "reason": str(r[7] or ""),
                    "created_at": r[8].isoformat() if r[8] else None,
                    "remaining_messages": int(r[9] or 0),
                }
                for r in cur.fetchall()
            ]

    def set_chat_ignored(
        self,
        *,
        platform: str,
        chat_id: str,
        canonical_chat_id: str | None = None,
        room_id: str | None = None,
        chat_name: str = "",
        is_group: bool | None = None,
        owner_user_id: str = "",
        reason: str = "",
    ) -> dict[str, Any]:
        """Add or update a chat (1:1 or group) on the ignore list so it is never archived or backfilled."""
        plat = (platform or "").strip().lower()
        cid = (chat_id or "").strip()
        if plat not in ("signal", "whatsapp", "messenger"):
            raise ValueError("Platforma musi być jedną z: whatsapp, messenger, signal")
        if not cid:
            raise ValueError("Wymagany identyfikator czatu (chat_id)")
        eff_canon = (canonical_chat_id or "").strip() or None
        eff_room = (room_id or "").strip() or (cid if cid.startswith("!") else None)
        eff_name = (chat_name or "").strip()
        eff_group = is_group
        eff_owner = (owner_user_id or "").strip().lower()
        eff_reason = (reason or "").strip()[:240]

        with self._tx() as cur:
            # Auto-enrich missing metadata from messages_archive if available
            cands = [x for x in dict.fromkeys((cid, eff_canon, eff_room)) if x]
            cur.execute(
                """
                SELECT MAX(chat_name),
                       BOOL_OR(is_group),
                       MAX(owner_user_id),
                       MAX(canonical_chat_id),
                       MAX(CASE WHEN chat_id LIKE '!%%' THEN chat_id END)
                FROM messages_archive
                WHERE platform = %s
                  AND (chat_id = ANY(%s) OR COALESCE(canonical_chat_id, chat_id) = ANY(%s))
                """,
                (plat, cands, cands),
            )
            row = cur.fetchone()
            if row:
                if not eff_name and row[0]:
                    eff_name = str(row[0])
                if eff_group is None and row[1] is not None:
                    eff_group = bool(row[1])
                if not eff_owner and row[2]:
                    eff_owner = str(row[2])
                if not eff_canon and row[3]:
                    eff_canon = str(row[3])
                if not eff_room and row[4]:
                    eff_room = str(row[4])
            if not eff_name:
                eff_name = cid
            if eff_group is None:
                eff_group = False

            cur.execute(
                """
                INSERT INTO ignored_chats (
                    platform, chat_id, canonical_chat_id, room_id, chat_name, is_group, owner_user_id, reason, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW())
                ON CONFLICT (platform, chat_id) DO UPDATE SET
                    canonical_chat_id = COALESCE(EXCLUDED.canonical_chat_id, ignored_chats.canonical_chat_id),
                    room_id = COALESCE(EXCLUDED.room_id, ignored_chats.room_id),
                    chat_name = CASE WHEN EXCLUDED.chat_name <> '' THEN EXCLUDED.chat_name ELSE ignored_chats.chat_name END,
                    is_group = EXCLUDED.is_group,
                    owner_user_id = CASE WHEN EXCLUDED.owner_user_id <> '' THEN EXCLUDED.owner_user_id ELSE ignored_chats.owner_user_id END,
                    reason = CASE WHEN EXCLUDED.reason <> '' THEN EXCLUDED.reason ELSE ignored_chats.reason END
                RETURNING created_at
                """,
                (plat, cid, eff_canon, eff_room, eff_name, bool(eff_group), eff_owner, eff_reason),
            )
            created_row = cur.fetchone()
        return {
            "ok": True,
            "platform": plat,
            "chat_id": cid,
            "canonical_chat_id": eff_canon,
            "room_id": eff_room,
            "chat_name": eff_name,
            "is_group": bool(eff_group),
            "owner_user_id": eff_owner,
            "reason": eff_reason,
            "created_at": created_row[0].isoformat() if created_row and created_row[0] else None,
        }

    def remove_chat_ignored(self, *, platform: str, chat_id: str) -> dict[str, Any]:
        """Remove a chat from the ignore list so future messages and backfills work normally again."""
        plat = (platform or "").strip().lower()
        cid = (chat_id or "").strip()
        if plat not in ("signal", "whatsapp", "messenger"):
            raise ValueError("Platforma musi być jedną z: whatsapp, messenger, signal")
        if not cid:
            raise ValueError("Wymagany identyfikator czatu (chat_id)")
        with self._tx() as cur:
            cur.execute(
                """
                DELETE FROM ignored_chats
                WHERE platform = %s AND (chat_id = %s OR canonical_chat_id = %s OR room_id = %s)
                """,
                (plat, cid, cid, cid),
            )
            removed = int(cur.rowcount)
        return {"ok": True, "platform": plat, "chat_id": cid, "removed": removed}

    def purge_chat_data(
        self,
        *,
        platform: str,
        chat_id: str,
        canonical_chat_id: str | None = None,
        room_id: str | None = None,
        chat_name: str = "",
        delete_db: bool = True,
        delete_memory: bool = True,
        include_vaults: bool = False,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """Preview or delete all DB records (messages, digests, sentiment) and/or derived memory (L2, exclusive L3) for one chat."""
        plat = (platform or "").strip().lower()
        cid = (chat_id or "").strip()
        if plat not in ("signal", "whatsapp", "messenger"):
            raise ValueError("Platforma musi być jedną z: whatsapp, messenger, signal")
        if not cid:
            raise ValueError("Wymagany identyfikator czatu (chat_id)")

        cands = [x for x in dict.fromkeys((cid, (canonical_chat_id or "").strip(), (room_id or "").strip())) if x]
        scope_sql = "" if include_vaults else " AND scope NOT LIKE 'PRIVATE:%%'"

        with self._tx() as cur:
            # Expand candidate chat IDs via any already-stored ignored_chats record
            cur.execute(
                """
                SELECT chat_id, canonical_chat_id, room_id, chat_name
                FROM ignored_chats
                WHERE platform = %s AND (chat_id = ANY(%s) OR canonical_chat_id = ANY(%s) OR room_id = ANY(%s))
                """,
                (plat, cands, cands, cands),
            )
            eff_name = (chat_name or "").strip()
            for r in cur.fetchall():
                for v in r[:3]:
                    if v and str(v) not in cands:
                        cands.append(str(v))
                if not eff_name and r[3]:
                    eff_name = str(r[3])

            # Locate matching messages in messages_archive
            cur.execute(
                f"""
                SELECT msg_id, chat_id, COALESCE(canonical_chat_id, chat_id), l2_session_id
                FROM messages_archive
                WHERE platform = %s
                  AND (chat_id = ANY(%s) OR COALESCE(canonical_chat_id, chat_id) = ANY(%s))
                  {scope_sql}
                """,
                (plat, cands, cands),
            )
            msg_rows = cur.fetchall()
            msg_ids = [int(r[0]) for r in msg_rows]
            all_cids = list(dict.fromkeys([*cands, *[str(r[1]) for r in msg_rows if r[1]], *[str(r[2]) for r in msg_rows if r[2]]]))
            cand_l2_sids = sorted({str(r[3]) for r in msg_rows if r[3]})

            # Digests matching this chat
            cur.execute(
                f"""
                SELECT digest_id FROM message_digests
                WHERE platform = %s
                  AND (chat_id = ANY(%s) OR (%s <> '' AND chat_name = %s))
                  {scope_sql}
                """,
                (plat, all_cids, eff_name, eff_name),
            )
            digest_ids = [int(r[0]) for r in cur.fetchall()]

            # Sentiment records & threads belonging to this chat
            sent_rec_ids: list[int] = []
            if msg_ids:
                cur.execute(
                    f"""
                    SELECT sentiment_id FROM sentiment_records
                    WHERE source_kind = 'message' AND source_id = ANY(%s) {scope_sql}
                    """,
                    (msg_ids,),
                )
                sent_rec_ids = [int(r[0]) for r in cur.fetchall()]
            cur.execute(
                f"""
                SELECT thread_id FROM sentiment_threads
                WHERE source_kind = 'message'
                  AND platform = %s
                  AND (chat_id = ANY(%s) OR canonical_chat_id = ANY(%s))
                  {scope_sql}
                """,
                (plat, all_cids, all_cids),
            )
            sent_thread_ids = [int(r[0]) for r in cur.fetchall()]

            # Exclusive L2 sessions (sessions linked to these messages with NO L1 voice & NO messages from other chats)
            excl_l2_sids: list[str] = []
            excl_l3_rows: list[dict[str, Any]] = []
            if cand_l2_sids:
                cur.execute(
                    f"""
                    SELECT m.session_id
                    FROM memory_l2 m
                    WHERE m.session_id = ANY(%s)
                      {'' if include_vaults else "AND m.scope NOT LIKE 'PRIVATE:%%'"}
                      AND NOT EXISTS (
                          SELECT 1 FROM memory_l1 l1 WHERE l1.session_id = m.session_id
                      )
                      AND NOT EXISTS (
                          SELECT 1 FROM messages_archive ma2
                          WHERE ma2.l2_session_id = m.session_id
                            AND NOT (ma2.msg_id = ANY(%s))
                      )
                    """,
                    (cand_l2_sids, msg_ids or [-1]),
                )
                excl_l2_sids = [str(r[0]) for r in cur.fetchall()]

            # Exclusive L3 facts whose ALL memory_l3_sources come solely from excl_l2_sids
            if excl_l2_sids:
                cur.execute(
                    f"""
                    SELECT f.fact_id, f.scope, f.flags, f.known_to, f.hidden_from, f.owner_id,
                           f.category, f.content, f.source, f.confidence, f.confirmed,
                           f.fact_date, f.fact_date_source, f.source_occurred_at
                    FROM memory_l3 f
                    WHERE EXISTS (
                        SELECT 1 FROM memory_l3_sources s1
                        WHERE s1.fact_id = f.fact_id AND s1.l2_session_id = ANY(%s)
                    )
                    AND NOT EXISTS (
                        SELECT 1 FROM memory_l3_sources s2
                        WHERE s2.fact_id = f.fact_id AND NOT (s2.l2_session_id = ANY(%s))
                    )
                    {'' if include_vaults else "AND f.scope NOT LIKE 'PRIVATE:%%'"}
                    """,
                    (excl_l2_sids, excl_l2_sids),
                )
                for r in cur.fetchall():
                    excl_l3_rows.append(
                        {
                            "fact_id": int(r[0]),
                            "scope": str(r[1]),
                            "flags": list(r[2] or []),
                            "known_to": list(r[3] or []),
                            "hidden_from": list(r[4] or []),
                            "owner_id": str(r[5] or "przemek"),
                            "category": str(r[6] or "fact"),
                            "content": str(r[7] or ""),
                            "source": str(r[8] or "chat"),
                            "confidence": float(r[9] or 0.8),
                            "confirmed": bool(r[10]),
                            "fact_date": r[11].isoformat() if r[11] else None,
                            "fact_date_source": str(r[12] or "source"),
                            "source_occurred_at": r[13].isoformat() if r[13] else None,
                        }
                    )

            if dry_run:
                return {
                    "ok": True,
                    "dry_run": True,
                    "platform": plat,
                    "chat_id": cid,
                    "chat_name": eff_name or cid,
                    "include_vaults": bool(include_vaults),
                    "messages": len(msg_ids),
                    "digests": len(digest_ids),
                    "sentiment_records": len(sent_rec_ids),
                    "sentiment_threads": len(sent_thread_ids),
                    "l2_sessions": len(excl_l2_sids),
                    "l3_facts": len(excl_l3_rows),
                    "l3_samples": [f["content"][:120] for f in excl_l3_rows[:5]],
                    "total_db": len(msg_ids) + len(digest_ids) + len(sent_rec_ids) + len(sent_thread_ids),
                    "total_memory": len(excl_l2_sids) + len(excl_l3_rows),
                }

            del_msgs = 0
            del_digests = 0
            del_sent_rec = 0
            del_sent_th = 0
            del_l2 = 0
            del_l3 = 0

            if delete_db:
                if sent_rec_ids:
                    cur.execute("DELETE FROM sentiment_records WHERE sentiment_id = ANY(%s)", (sent_rec_ids,))
                    del_sent_rec = int(cur.rowcount)
                if sent_thread_ids:
                    cur.execute("DELETE FROM sentiment_threads WHERE thread_id = ANY(%s)", (sent_thread_ids,))
                    del_sent_th = int(cur.rowcount)
                if msg_ids:
                    cur.execute("DELETE FROM messages_archive WHERE msg_id = ANY(%s)", (msg_ids,))
                    del_msgs = int(cur.rowcount)
                if digest_ids:
                    cur.execute("DELETE FROM message_digests WHERE digest_id = ANY(%s)", (digest_ids,))
                    del_digests = int(cur.rowcount)

            if delete_memory:
                excl_l3_ids = [int(f["fact_id"]) for f in excl_l3_rows]
                if excl_l3_ids:
                    cur.execute("DELETE FROM memory_l3 WHERE fact_id = ANY(%s)", (excl_l3_ids,))
                    del_l3 = int(cur.rowcount)
                if excl_l2_sids:
                    cur.execute("UPDATE messages_archive SET l2_session_id = NULL, compressed_to_l2 = FALSE WHERE l2_session_id = ANY(%s)", (excl_l2_sids,))
                    cur.execute("DELETE FROM memory_l2 WHERE session_id = ANY(%s)", (excl_l2_sids,))
                    del_l2 = int(cur.rowcount)

        return {
            "ok": True,
            "dry_run": False,
            "platform": plat,
            "chat_id": cid,
            "chat_name": eff_name or cid,
            "include_vaults": bool(include_vaults),
            "delete_db": bool(delete_db),
            "delete_memory": bool(delete_memory),
            "messages": del_msgs,
            "digests": del_digests,
            "sentiment_records": del_sent_rec,
            "sentiment_threads": del_sent_th,
            "l2_sessions": del_l2,
            "l3_facts": del_l3,
            "deleted_l3_facts": excl_l3_rows if (delete_memory and del_l3 > 0) else [],
            "total_deleted": del_msgs + del_digests + del_sent_rec + del_sent_th + del_l2 + del_l3,
        }

    def get_chat_scope_override(self, platform: str, chat_id: str, canonical_chat_id: str | None = None) -> str | None:
        cids = [c for c in dict.fromkeys((canonical_chat_id, chat_id)) if c]
        if not cids:
            return None
        with self._tx() as cur:
            cur.execute(
                "SELECT scope FROM chat_scope_overrides WHERE platform = %s AND chat_id = ANY(%s) ORDER BY updated_at DESC LIMIT 1",
                (platform, cids),
            )
            row = cur.fetchone()
            return str(row[0]) if row else None

    def set_chat_scope_override(self, *, platform: str, chat_id: str, scope: str) -> dict[str, Any]:
        """Set manual scope override for a chat (canonical or room ID) and propagate to messages, digests, L2, and L3."""
        if platform not in ("signal", "whatsapp", "messenger"):
            raise ValueError("Platforma musi być jedną z: whatsapp, messenger, signal")
        if scope not in ("HOUSEHOLD", "PRIVATE:przemek", "PRIVATE:marta"):
            raise ValueError("Zakres musi być jednym z: HOUSEHOLD, PRIVATE:przemek, PRIVATE:marta")
        with self._tx() as cur:
            cur.execute(
                """
                INSERT INTO chat_scope_overrides (platform, chat_id, scope, updated_at)
                VALUES (%s, %s, %s, NOW())
                ON CONFLICT (platform, chat_id) DO UPDATE SET scope = EXCLUDED.scope, updated_at = NOW()
                """,
                (platform, chat_id, scope),
            )
            cur.execute(
                """
                UPDATE messages_archive
                SET scope = %s
                WHERE platform = %s AND (COALESCE(canonical_chat_id, chat_id) = %s OR chat_id = %s)
                """,
                (scope, platform, chat_id, chat_id),
            )
            m_upd = int(cur.rowcount)
            cur.execute(
                """
                UPDATE message_digests
                SET scope = %s
                WHERE platform = %s AND (chat_id = %s OR chat_id IN (
                    SELECT DISTINCT chat_id FROM messages_archive
                    WHERE platform = %s AND COALESCE(canonical_chat_id, chat_id) = %s
                ))
                """,
                (scope, platform, chat_id, platform, chat_id),
            )
            d_upd = int(cur.rowcount)
            cur.execute(
                """
                UPDATE memory_l2
                SET scope = %s
                WHERE session_id IN (
                    SELECT DISTINCT l2_session_id
                    FROM messages_archive
                    WHERE platform = %s AND (COALESCE(canonical_chat_id, chat_id) = %s OR chat_id = %s)
                      AND l2_session_id IS NOT NULL
                )
                """,
                (scope, platform, chat_id, chat_id),
            )
            l2_upd = int(cur.rowcount)
            l3_upd = 0
            if scope.startswith("PRIVATE:"):
                owner = scope.split(":", 1)[1]
                cur.execute(
                    r"""
                    UPDATE memory_l3 f
                    SET scope = %s, owner_id = %s
                    WHERE EXISTS (
                        SELECT 1 FROM memory_l3_sources s
                        JOIN memory_l2 m ON m.session_id = s.l2_session_id
                        WHERE s.fact_id = f.fact_id AND m.scope = %s
                    )
                    AND NOT EXISTS (
                        SELECT 1 FROM memory_l3_sources s
                        JOIN memory_l2 m ON m.session_id = s.l2_session_id
                        WHERE s.fact_id = f.fact_id AND m.scope = 'HOUSEHOLD'
                    )
                    """,
                    (scope, owner, scope),
                )
                l3_upd = int(cur.rowcount)
        return {
            "platform": platform,
            "chat_id": chat_id,
            "scope": scope,
            "messages_updated": m_upd,
            "digests_updated": d_upd,
            "l2_updated": l2_upd,
            "l3_updated": l3_upd,
        }

    def list_archived_chats_with_scopes(self, *, include_vaults: bool = False) -> list[dict[str, Any]]:
        """List all archived chats grouped by canonical chat ID across all paired accounts."""
        where = "TRUE" if include_vaults else "ma.scope NOT LIKE 'PRIVATE:%%'"
        with self._tx() as cur:
            cur.execute(
                f"""
                WITH grouped AS (
                    SELECT ma.platform,
                           COALESCE(ma.canonical_chat_id, ma.chat_id) AS eff_chat_id,
                           ARRAY_AGG(DISTINCT ma.chat_id ORDER BY ma.chat_id) AS room_ids,
                           COALESCE(
                               MAX(ma.chat_id) FILTER (WHERE ma.chat_id LIKE '!%%'),
                               MIN(ma.chat_id)
                           ) AS preferred_room_id,
                           COALESCE(
                               MAX(ma.chat_name) FILTER (WHERE ma.chat_id LIKE '!%%' AND ma.chat_name !~ '_[0-9]+$'),
                               MAX(ma.chat_name)
                           ) AS chat_name,
                           BOOL_OR(ma.is_group) AS is_group,
                           MAX(ma.owner_user_id) AS owner_user_id,
                           MIN(CASE WHEN ma.scope = 'HOUSEHOLD' THEN '0' ELSE '1' || ma.scope END) AS scope_sort,
                           MAX(ma.scope) AS scope_any,
                           COUNT(DISTINCT ma.msg_id) AS msg_count,
                           COUNT(DISTINCT ma.msg_id) FILTER (WHERE ma.compressed_to_l2) AS compressed_count,
                           MAX(ma.sent_at) AS latest,
                           ARRAY_REMOVE(ARRAY_AGG(DISTINCT owner_el), NULL) AS seen_owners
                    FROM messages_archive ma
                    LEFT JOIN LATERAL unnest(
                        CASE WHEN cardinality(ma.seen_by_owners) > 0 THEN ma.seen_by_owners ELSE ARRAY[ma.owner_user_id] END
                    ) AS owner_el ON TRUE
                    WHERE {where}
                    GROUP BY ma.platform, COALESCE(ma.canonical_chat_id, ma.chat_id)
                )
                SELECT g.platform,
                       g.eff_chat_id,
                       g.chat_name,
                       g.is_group,
                       g.owner_user_id,
                       CASE WHEN g.scope_sort = '0' THEN 'HOUSEHOLD' ELSE g.scope_any END AS eff_scope,
                       g.msg_count,
                       g.compressed_count,
                       g.latest,
                       EXISTS (
                           SELECT 1 FROM chat_scope_overrides co
                           WHERE co.platform = g.platform
                             AND (co.chat_id = g.eff_chat_id OR co.chat_id = ANY(g.room_ids))
                       ) AS has_override,
                       g.seen_owners,
                       EXISTS (
                           SELECT 1 FROM ignored_chats ic
                           WHERE ic.platform = g.platform
                             AND (
                               ic.chat_id = g.eff_chat_id
                               OR ic.chat_id = ANY(g.room_ids)
                               OR ic.canonical_chat_id = g.eff_chat_id
                               OR ic.room_id = ANY(g.room_ids)
                             )
                       ) AS is_ignored,
                       g.preferred_room_id AS sample_room_id
                FROM grouped g
                ORDER BY g.msg_count DESC, g.latest DESC
                LIMIT 120
                """
            )
            return [
                {
                    "platform": str(r[0]),
                    "chat_id": str(r[1]),
                    "chat_name": str(r[2] or r[1]),
                    "is_group": bool(r[3]),
                    "owner_user_id": str(r[4] or "przemek"),
                    "scope": str(r[5] or "HOUSEHOLD"),
                    "messages_count": int(r[6] or 0),
                    "compressed_count": int(r[7] or 0),
                    "latest": r[8].isoformat() if r[8] else None,
                    "has_override": bool(r[9]),
                    "seen_by_owners": sorted(str(x) for x in (r[10] or []) if x),
                    "ignored": bool(r[11]),
                    "room_id": str(r[12]) if r[12] and str(r[12]).startswith("!") else None,
                }
                for r in cur.fetchall()
            ]

    def reclassify_archived_chat_scopes(self, resident_phones: Mapping[str, str]) -> dict[str, Any]:
        """Re-evaluate HOUSEHOLD vs PRIVATE:<owner> scope across all canonical chats using resident phones, Synapse members & seen_by_owners."""
        from .message_bridges import resolve_chat_scope  # noqa: PLC0415

        res_ids = self.load_resident_bridge_identifiers(resident_phones)

        room_members: dict[str, list[str]] = {}
        room_non_bot_counts: dict[str, int] = {}
        s_conn = None
        try:
            s_conn = self._connect_sibling_db("synapse")
            with s_conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT rm.room_id, rm.user_id
                    FROM room_memberships rm
                    JOIN current_state_events cse ON cse.event_id = rm.event_id
                    WHERE rm.membership = 'join'
                    """
                )
                for rid, uid in cur.fetchall():
                    u_low = str(uid or "").lower()
                    if u_low.startswith(("@whatsappbot:", "@facebookbot:", "@metabot:")):
                        continue
                    room_members.setdefault(str(rid), []).append(str(uid))
                room_non_bot_counts = {rid: len(ms) for rid, ms in room_members.items()}
        except Exception as exc:
            log.debug("Could not inspect Synapse room_memberships during reclassification: %s", exc)
        finally:
            if s_conn is not None:
                try:
                    s_conn.close()
                except Exception:
                    pass

        overrides: dict[tuple[str, str], str] = {}
        chats: list[tuple[str, str, list[str], str, bool, str, list[str]]] = []
        with self._tx() as cur:
            cur.execute("SELECT platform, chat_id, scope FROM chat_scope_overrides")
            for p, cid, sc in cur.fetchall():
                overrides[(str(p), str(cid))] = str(sc)
            cur.execute(
                """
                SELECT platform,
                       COALESCE(canonical_chat_id, chat_id) AS eff_cid,
                       ARRAY_AGG(DISTINCT chat_id) AS room_ids,
                       MAX(chat_name),
                       BOOL_OR(is_group),
                       MAX(owner_user_id),
                       ARRAY_REMOVE(ARRAY_AGG(DISTINCT owner_el), NULL) AS seen_owners
                FROM messages_archive
                LEFT JOIN LATERAL unnest(
                    CASE WHEN cardinality(seen_by_owners) > 0 THEN seen_by_owners ELSE ARRAY[owner_user_id] END
                ) AS owner_el ON TRUE
                GROUP BY platform, COALESCE(canonical_chat_id, chat_id)
                """
            )
            chats = [
                (
                    str(r[0]),
                    str(r[1]),
                    [str(x) for x in (r[2] or []) if x],
                    str(r[3] or ""),
                    bool(r[4]),
                    str(r[5] or "przemek"),
                    [str(x).lower() for x in (r[6] or []) if x],
                )
                for r in cur.fetchall()
            ]

        counts = {"chats_total": len(chats), "household_chats": 0, "vault_chats": 0, "messages_updated": 0, "l2_updated": 0, "l3_updated": 0}
        wa_portals = self._load_bridge_identities("whatsapp")[1]
        meta_portals = self._load_bridge_identities("messenger")[1]
        with self._tx() as cur:
            for plat, eff_cid, room_ids, cname, was_group, owner, seen_owners in chats:
                members_set: set[str] = set()
                max_non_bot = 0
                portal_is_group: bool | None = None
                p_map = wa_portals if plat == "whatsapp" else (meta_portals if plat == "messenger" else {})
                for rid in room_ids:
                    for m in room_members.get(rid, []):
                        members_set.add(m)
                    max_non_bot = max(max_non_bot, room_non_bot_counts.get(rid, 0))
                    pi = p_map.get(rid)
                    if pi:
                        if pi.get("remote_id"):
                            members_set.add(str(pi["remote_id"]))
                        portal_is_group = pi["room_type"] != "dm"
                # Any resident account that observed this canonical chat is definitively a member!
                for so in seen_owners:
                    if so in ("przemek", "marta"):
                        members_set.add(f"@{so}:alfred.local")
                if portal_is_group is not None:
                    eff_group = portal_is_group
                else:
                    eff_group = (max_non_bot > 2) if max_non_bot > 0 else was_group
                ov_sc = overrides.get((plat, eff_cid))
                if ov_sc is None:
                    for rid in room_ids:
                        if (plat, rid) in overrides:
                            ov_sc = overrides[(plat, rid)]
                            break
                new_scope = resolve_chat_scope(
                    owner_user_id=owner,
                    member_ids=list(members_set),
                    chat_name=cname,
                    is_group=eff_group,
                    resident_identifiers=res_ids,
                    override_scope=ov_sc,
                )
                if new_scope == "HOUSEHOLD":
                    counts["household_chats"] += 1
                else:
                    counts["vault_chats"] += 1
                cur.execute(
                    """
                    UPDATE messages_archive
                    SET scope = %s, is_group = %s
                    WHERE platform = %s AND COALESCE(canonical_chat_id, chat_id) = %s
                    """,
                    (new_scope, bool(eff_group), plat, eff_cid),
                )
                counts["messages_updated"] += int(cur.rowcount)
                cur.execute(
                    "UPDATE message_digests SET scope = %s WHERE platform = %s AND (chat_id = %s OR chat_id = ANY(%s))",
                    (new_scope, plat, eff_cid, room_ids),
                )
                cur.execute(
                    """
                    UPDATE memory_l2
                    SET scope = %s
                    WHERE session_id IN (
                        SELECT DISTINCT l2_session_id
                        FROM messages_archive
                        WHERE platform = %s AND COALESCE(canonical_chat_id, chat_id) = %s
                          AND l2_session_id IS NOT NULL
                    )
                    """,
                    (new_scope, plat, eff_cid),
                )
                counts["l2_updated"] += int(cur.rowcount)

            # Propagate PRIVATE:* scope to L3 facts extracted exclusively from private L2 threads
            for priv_owner in ("przemek", "marta"):
                priv_sc = f"PRIVATE:{priv_owner}"
                cur.execute(
                    r"""
                    UPDATE memory_l3 f
                    SET scope = %s, owner_id = %s
                    WHERE f.scope = 'HOUSEHOLD'
                      AND (
                          EXISTS (
                              SELECT 1 FROM memory_l3_sources s
                              JOIN memory_l2 m ON m.session_id = s.l2_session_id
                              WHERE s.fact_id = f.fact_id AND m.scope = %s
                          )
                          OR (
                              NOT EXISTS (SELECT 1 FROM memory_l3_sources s WHERE s.fact_id = f.fact_id)
                              AND EXISTS (
                                  SELECT 1 FROM messages_archive ma
                                  WHERE ma.scope = %s
                                    AND length(trim(regexp_replace(ma.chat_name, '\s*\((WA|FB|Messenger)\)\s*$', '', 'i'))) >= 4
                                    AND (
                                        f.source ILIKE ('%%' || trim(regexp_replace(ma.chat_name, '\s*\((WA|FB|Messenger)\)\s*$', '', 'i')) || '%%')
                                        OR f.content ILIKE ('%%' || trim(regexp_replace(ma.chat_name, '\s*\((WA|FB|Messenger)\)\s*$', '', 'i')) || '%%')
                                    )
                              )
                          )
                      )
                      AND NOT EXISTS (
                          SELECT 1 FROM memory_l3_sources s
                          JOIN memory_l2 m ON m.session_id = s.l2_session_id
                          WHERE s.fact_id = f.fact_id AND m.scope = 'HOUSEHOLD'
                      )
                    """,
                    (priv_sc, priv_owner, priv_sc, priv_sc),
                )
                counts["l3_updated"] += int(cur.rowcount)
        return counts

    def upsert_bridge_health(
        self,
        *,
        bridge_name: str,
        status: str,
        details: Mapping[str, Any] | None = None,
        last_event_at: dt.datetime | None = None,
    ) -> None:
        with self._tx() as cur:
            cur.execute(
                """
                INSERT INTO bridge_health (bridge_name, status, last_event_at, last_check_at, details)
                VALUES (%s, %s, %s, NOW(), %s::jsonb)
                ON CONFLICT (bridge_name) DO UPDATE SET
                    status = EXCLUDED.status,
                    last_event_at = COALESCE(EXCLUDED.last_event_at, bridge_health.last_event_at),
                    last_check_at = NOW(),
                    details = EXCLUDED.details
                """,
                (bridge_name, status, last_event_at, json.dumps(dict(details or {}), ensure_ascii=False)),
            )

    def get_bridge_health(self) -> list[dict[str, Any]]:
        with self._tx() as cur:
            cur.execute(
                "SELECT bridge_name, status, last_event_at, last_check_at, details FROM bridge_health ORDER BY bridge_name"
            )
            return [
                {
                    "bridge_name": r[0],
                    "status": r[1],
                    "last_event_at": r[2].isoformat() if r[2] else None,
                    "last_check_at": r[3].isoformat() if r[3] else None,
                    "details": r[4] or {},
                }
                for r in cur.fetchall()
            ]

    # --- Vault-Free Admin Statistics, Browsing, Audit & Date-Range Purge (NO VAULT ACCESS!) ---
    # Every admin query strictly excludes `PRIVATE:*` scopes and `SECRET`-flagged rows, and
    # NEVER reads `vault_access_log`.

    def admin_memory_stats(self, *, include_vaults: bool = False) -> dict[str, Any]:
        """Return L1/L2/L3/KG/Messages statistics (excludes vaults unless `include_vaults=True` in debug mode)."""
        l2_where = "TRUE" if include_vaults else "scope NOT LIKE 'PRIVATE:%%'"
        l3_where = "TRUE" if include_vaults else "scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(flags))"
        kg_where = "TRUE" if include_vaults else "scope NOT LIKE 'PRIVATE:%%'"
        msg_where = "TRUE" if include_vaults else "scope NOT LIKE 'PRIVATE:%%'"
        with self._tx() as cur:
            cur.execute(
                """
                SELECT COUNT(*),
                       MIN(ts),
                       MAX(ts),
                       COUNT(*) FILTER (WHERE ts >= NOW() - INTERVAL '24 hours'),
                       COUNT(*) FILTER (WHERE text_refined IS NOT NULL)
                FROM memory_l1
                """
            )
            l1_tot, l1_min, l1_max, l1_24h, l1_ref = cur.fetchone()
            cur.execute("SELECT zone, COUNT(*) FROM memory_l1 GROUP BY zone ORDER BY COUNT(*) DESC")
            l1_zones = [{"zone": str(r[0]), "count": int(r[1])} for r in cur.fetchall()]

            cur.execute(
                f"""
                SELECT COUNT(*),
                       COUNT(*) FILTER (WHERE embedding IS NOT NULL),
                       MIN(started_at),
                       MAX(updated_at),
                       COUNT(*) FILTER (WHERE scope = 'HOUSEHOLD'),
                       COUNT(*) FILTER (WHERE scope LIKE 'PRIVATE:%%')
                FROM memory_l2
                WHERE {l2_where}
                """
            )
            l2_tot, l2_emb, l2_min, l2_max, l2_hh, l2_priv = cur.fetchone()
            cur.execute(f"SELECT zone, COUNT(*) FROM memory_l2 WHERE {l2_where} GROUP BY zone ORDER BY COUNT(*) DESC")
            l2_zones = [{"zone": str(r[0]), "count": int(r[1])} for r in cur.fetchall()]

            cur.execute(
                f"""
                SELECT COUNT(*),
                       COUNT(*) FILTER (WHERE confirmed = TRUE),
                       COUNT(*) FILTER (WHERE embedding IS NOT NULL),
                       MIN(created_at),
                       MAX(created_at),
                       COUNT(*) FILTER (WHERE scope = 'HOUSEHOLD' AND NOT ('SECRET' = ANY(flags))),
                       COUNT(*) FILTER (WHERE scope = 'PRIVATE:przemek' OR (owner_id = 'przemek' AND 'SECRET' = ANY(flags))),
                       COUNT(*) FILTER (WHERE scope = 'PRIVATE:marta' OR (owner_id = 'marta' AND 'SECRET' = ANY(flags)))
                FROM memory_l3
                WHERE {l3_where}
                """
            )
            l3_tot, l3_conf, l3_emb, l3_min, l3_max, l3_hh, l3_vp, l3_vm = cur.fetchone()
            l3_vaults_by_owner: dict[str, int] = {}
            if include_vaults:
                cur.execute(
                    f"""
                    SELECT CASE
                             WHEN scope LIKE 'PRIVATE:%%' THEN SUBSTRING(scope FROM 9)
                             WHEN owner_id IS NOT NULL AND owner_id <> '' THEN LOWER(owner_id)
                             ELSE 'other'
                           END AS v_owner,
                           COUNT(*)
                    FROM memory_l3
                    WHERE {l3_where}
                      AND (scope LIKE 'PRIVATE:%%' OR 'SECRET' = ANY(flags))
                    GROUP BY v_owner
                    """
                )
                for vo, vcnt in cur.fetchall():
                    if vo:
                        l3_vaults_by_owner[str(vo).lower()] = int(vcnt or 0)

            cur.execute(
                f"""
                SELECT category, COUNT(*)
                FROM memory_l3
                WHERE {l3_where}
                GROUP BY category ORDER BY COUNT(*) DESC
                """
            )
            l3_cats = [{"category": str(r[0]), "count": int(r[1])} for r in cur.fetchall()]

            cur.execute(f"SELECT COUNT(*) FROM kg_entities WHERE {kg_where}")
            kg_ent = int(cur.fetchone()[0])
            cur.execute(f"SELECT COUNT(*) FROM kg_relations WHERE {kg_where}")
            kg_rel = int(cur.fetchone()[0])

            cur.execute(
                f"""
                SELECT platform, kind, COUNT(*)
                FROM messages_archive
                WHERE {msg_where}
                GROUP BY platform, kind ORDER BY platform, kind
                """
            )
            msg_by_pk = [{"platform": str(r[0]), "kind": str(r[1]), "count": int(r[2])} for r in cur.fetchall()]
            cur.execute(
                f"""
                SELECT COUNT(*),
                       COUNT(*) FILTER (
                           WHERE action_today = TRUE
                             AND status = 'active'
                             AND (recurrence <> 'none' OR expires_at IS NULL OR expires_at >= NOW())
                             AND (snoozed_until IS NULL OR snoozed_until <= NOW())
                       )
                FROM message_digests
                WHERE {msg_where}
                """
            )
            dig_tot, dig_act = cur.fetchone()

            cur.execute("SELECT COUNT(*) FROM router_training_queue WHERE processed = FALSE")
            rt_pending = int(cur.fetchone()[0])
            cur.execute("SELECT COUNT(*) FROM router_training_examples")
            rt_examples = int(cur.fetchone()[0])
            cur.execute(f"SELECT COUNT(*) FROM proactive_reminders WHERE {msg_where} AND status IN ('pending', 'sent')")
            rem_cnt = int((cur.fetchone() or (0,))[0] or 0)
            cur.execute(f"SELECT COUNT(*) FROM notifications WHERE {msg_where}")
            notif_cnt = int((cur.fetchone() or (0,))[0] or 0)

        l3_out: dict[str, Any] = {
            "total_public": int(l3_hh or 0),  # kept for backward compatibility (HOUSEHOLD count)
            "total_household": int(l3_hh or 0),
            "total": int(l3_tot or 0),
            "confirmed": int(l3_conf or 0),
            "with_embeddings": int(l3_emb or 0),
            "earliest": l3_min.isoformat() if l3_min else None,
            "latest": l3_max.isoformat() if l3_max else None,
            "by_category": l3_cats,
        }
        if include_vaults:
            from .household import get_household_config  # noqa: PLC0415

            hh = get_household_config()
            ordered_vaults: dict[str, int] = {}
            for aid in hh.adult_ids:
                ordered_vaults[aid] = int(l3_vaults_by_owner.get(aid, 0))
            for k_vo, v_vo in l3_vaults_by_owner.items():
                if k_vo not in ordered_vaults:
                    ordered_vaults[k_vo] = int(v_vo)
            l3_out["vaults_by_owner"] = ordered_vaults
            l3_out["vault_przemek"] = int(l3_vp or 0)
            l3_out["vault_marta"] = int(l3_vm or 0)
            l3_out["vault_total"] = int((l3_tot or 0) - (l3_hh or 0))

        l2_out: dict[str, Any] = {
            "total": int(l2_tot or 0),
            "household": int(l2_hh or 0),
            "with_embeddings": int(l2_emb or 0),
            "earliest": l2_min.isoformat() if l2_min else None,
            "latest": l2_max.isoformat() if l2_max else None,
            "by_zone": l2_zones,
        }
        if include_vaults:
            l2_out["vault_total"] = int(l2_priv or 0)

        return {
            "vaults_accessible": bool(include_vaults),
            "vault_notice": (
                "TRYB DEBUG: Podgląd sejfów osobistych (PRIVATE:*) jest odblokowany w panelu."
                if include_vaults
                else "Tryb normalny: panel pokazuje wyłącznie wspólną pamięć domową (HOUSEHOLD); sejfy osobiste (PRIVATE:*) są ukryte na poziomie SQL."
            ),
            "l1": {
                "total": int(l1_tot or 0),
                "last_24h": int(l1_24h or 0),
                "refined": int(l1_ref or 0),
                "earliest": l1_min.isoformat() if l1_min else None,
                "latest": l1_max.isoformat() if l1_max else None,
                "by_zone": l1_zones,
            },
            "l2": l2_out,
            "l3": l3_out,
            "kg": {"entities": kg_ent, "relations": kg_rel},
            "messages": {
                "total_public": sum(x["count"] for x in msg_by_pk),
                "by_platform_kind": msg_by_pk,
                "digests_total": int(dig_tot or 0),
                "digests_action_today": int(dig_act or 0),
            },
            "chat_apps": self.admin_chat_apps_stats(include_vaults=include_vaults),
            "router_training": {"pending_queue": rt_pending, "examples": rt_examples},
            "proactive": {"reminders_count": rem_cnt, "notifications_count": notif_cnt},
        }

    def fetch_recent_uncompressed_l1(
        self,
        *,
        minutes: int = 120,
        limit: int = 12,
        zone: str | None = None,
        allowed_scopes: Sequence[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch recent raw L1 voice transcripts (uncompressed or very fresh) strictly filtered by `allowed_scopes`."""
        scopes = [str(s) for s in (allowed_scopes if allowed_scopes is not None else ("HOUSEHOLD",)) if s]
        if not scopes:
            return []
        mins = max(5, min(int(minutes or 120), 24 * 60))
        lim = max(1, min(int(limit or 12), 30))
        conds = ["scope = ANY(%s)", "ts >= NOW() - (%s || ' minutes')::interval"]
        params: list[Any] = [scopes, mins]
        if zone:
            conds.append("zone = %s")
            params.append(zone)
        with self._tx() as cur:
            cur.execute(
                f"""
                SELECT utterance_id, ts, zone, speaker, COALESCE(NULLIF(text_refined, ''), text_fast) AS body,
                       scope, session_id
                FROM memory_l1
                WHERE {' AND '.join(conds)}
                ORDER BY ts DESC
                LIMIT %s
                """,
                (*params, lim),
            )
            rows = cur.fetchall()
        out = [
            {
                "utterance_id": int(r[0]),
                "ts": r[1].isoformat() if r[1] else None,
                "zone": str(r[2] or "dom"),
                "speaker": str(r[3] or "unknown"),
                "text": str(r[4] or ""),
                "scope": str(r[5] or "HOUSEHOLD"),
                "session_id": str(r[6]) if r[6] else None,
            }
            for r in reversed(rows)
            if str(r[4] or "").strip()
        ]
        return out

    def search_memory_l1(
        self,
        query: str,
        *,
        days: int = 30,
        limit: int = 8,
        allowed_scopes: Sequence[str] | None = None,
        speakers: Sequence[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Search raw L1 voice transcripts by Polish stems + optional speaker filter (strictly scope-filtered)."""
        scopes = [str(s) for s in (allowed_scopes if allowed_scopes is not None else ("HOUSEHOLD",)) if s]
        if not scopes:
            return []
        tokens = _extract_search_tokens(query)
        sp_list = [str(s).strip().lower() for s in (speakers or ()) if str(s or "").strip()]
        if not tokens and not sp_list:
            return self.fetch_recent_uncompressed_l1(minutes=180, limit=limit, allowed_scopes=scopes)
        lim = max(1, min(int(limit or 8), 25))
        conds = ["scope = ANY(%s)", "ts >= NOW() - (%s || ' days')::interval"]
        params: list[Any] = [scopes, max(1, int(days or 30))]
        if sp_list:
            conds.append("LOWER(speaker) = ANY(%s)")
            params.append(sp_list)
        if tokens:
            sel = tokens[:4]
            parts = []
            for tok in sel:
                pat = rf"\m{_polish_word_stem(tok)}"
                parts.append("(COALESCE(NULLIF(text_refined, ''), text_fast) ~* %s)")
                params.append(pat)
            conds.append("(" + " OR ".join(parts) + ")")
        with self._tx() as cur:
            cur.execute(
                f"""
                SELECT utterance_id, ts, zone, speaker, COALESCE(NULLIF(text_refined, ''), text_fast) AS body,
                       scope, session_id
                FROM memory_l1
                WHERE {' AND '.join(conds)}
                ORDER BY ts DESC
                LIMIT %s
                """,
                (*params, lim),
            )
            rows = cur.fetchall()
        return [
            {
                "utterance_id": int(r[0]),
                "ts": r[1].isoformat() if r[1] else None,
                "zone": str(r[2] or "dom"),
                "speaker": str(r[3] or "unknown"),
                "text": str(r[4] or ""),
                "scope": str(r[5] or "HOUSEHOLD"),
                "session_id": str(r[6]) if r[6] else None,
            }
            for r in reversed(rows)
            if str(r[4] or "").strip()
        ]

    def search_messages_archive(
        self,
        query: str,
        *,
        limit: int = 6,
        platform: str | None = None,
        days: int = 365,
        allowed_scopes: Sequence[str] | None = None,
        sender_person_ids: Sequence[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Search archived WhatsApp/Messenger/Signal messages restricted to `allowed_scopes` via FTS + stem ILIKE + person ID."""
        q = (query or "").strip()
        lim = max(1, min(int(limit), 30))
        scopes = [str(s) for s in (allowed_scopes if allowed_scopes is not None else ("HOUSEHOLD",)) if s]
        if not scopes:
            return []
        plat = (platform or "").strip().lower() or None
        if plat is None:
            ql = q.lower()
            if "whatsapp" in ql or "whatsap" in ql:
                plat = "whatsapp"
            elif "messenger" in ql or "facebook" in ql:
                plat = "messenger"
            elif "signal" in ql:
                plat = "signal"

        clauses = ["scope = ANY(%s)", "sent_at >= NOW() - (%s || ' days')::interval"]
        base_params: list[Any] = [scopes, int(days)]
        if plat in ("whatsapp", "messenger", "signal"):
            clauses.append("platform = %s")
            base_params.append(plat)
        person_ids = [str(p).strip().lower() for p in (sender_person_ids or ()) if str(p or "").strip()]
        if person_ids:
            clauses.append("(LOWER(COALESCE(sender_person_id, '')) = ANY(%s) OR LOWER(chat_name) ~* %s)")
            base_params.append(person_ids)
            base_params.append("|".join(re.escape(p) for p in person_ids))
        base_where = " AND ".join(clauses)

        def _fmt(rows: list[tuple[Any, ...]]) -> list[dict[str, Any]]:
            return [
                {
                    "msg_id": int(r[0]),
                    "platform": r[1],
                    "chat_name": r[2],
                    "is_group": bool(r[3]),
                    "sender_name": r[4],
                    "owner_user_id": r[5],
                    "kind": r[6],
                    "content": r[7],
                    "sent_at": r[8].isoformat() if r[8] else None,
                    "scope": str(r[9] or "HOUSEHOLD"),
                }
                for r in rows
            ]

        explicit_chat_cue = bool(
            plat is not None
            or any(k in q.lower() for k in ("wiadomoś", "wiadomos", "pisał", "napisał", "wysłał", "czacie", "grupy przedszkol", "kurier"))
        )
        tokens = _extract_search_tokens(q)

        with self._tx() as cur:
            rows: list[tuple[Any, ...]] = []
            if q and (tokens or explicit_chat_cue):
                fts_q = " ".join(tokens) if tokens else q
                cur.execute(
                    f"""
                    SELECT msg_id, platform, chat_name, is_group, sender_name, owner_user_id, kind, content, sent_at, scope
                    FROM messages_archive
                    WHERE {base_where}
                      AND search_tsv @@ plainto_tsquery('simple', %s)
                    ORDER BY ts_rank(search_tsv, plainto_tsquery('simple', %s)) DESC, sent_at DESC
                    LIMIT %s
                    """,
                    (*base_params, fts_q, fts_q, lim),
                )
                rows = cur.fetchall()
                if not rows and tokens:
                    # High-precision word-start stem match:
                    # - Uses PostgreSQL `\m` word-start boundary (so "wart" NEVER matches "otwarte"!)
                    # - Requires >=2 distinct content tokens when query has >=2 tokens (never single-word OR noise!)
                    # - Single-token queries require len >= 5 or an explicit chat cue (e.g. "Co pisał Tomek na WhatsAppie?")
                    sel_tokens = tokens[:4]
                    if len(sel_tokens) >= 2 or len(sel_tokens[0]) >= 5 or explicit_chat_cue:
                        min_hits = 2 if len(sel_tokens) >= 2 else 1
                        score_terms: list[str] = []
                        score_params: list[Any] = []
                        for tok in sel_tokens:
                            pat = rf"\m{_polish_word_stem(tok)}"
                            score_terms.append(
                                "(CASE WHEN (content ~* %s OR chat_name ~* %s OR sender_name ~* %s) THEN 1 ELSE 0 END)"
                            )
                            score_params.extend([pat, pat, pat])
                        score_expr = " + ".join(score_terms)
                        cur.execute(
                            f"""
                            SELECT msg_id, platform, chat_name, is_group, sender_name, owner_user_id, kind, content, sent_at, scope
                            FROM messages_archive
                            WHERE {base_where}
                              AND ({score_expr}) >= %s
                            ORDER BY ({score_expr}) DESC, sent_at DESC
                            LIMIT %s
                            """,
                            (*base_params, *score_params, min_hits, *score_params, lim),
                        )
                        rows = cur.fetchall()

            # Explicit chat-platform / message query fallback: return most recent messages from that platform
            if not rows and explicit_chat_cue:
                cur.execute(
                    f"""
                    SELECT msg_id, platform, chat_name, is_group, sender_name, owner_user_id, kind, content, sent_at, scope
                    FROM messages_archive
                    WHERE {base_where}
                    ORDER BY sent_at DESC
                    LIMIT %s
                    """,
                    (*base_params, lim),
                )
                rows = cur.fetchall()
            return _fmt(rows)

    def admin_chat_apps_stats(self, *, include_vaults: bool = False) -> dict[str, Any]:
        """Per-platform statistics (WhatsApp, Messenger, Signal) for Admin Overview & Memory tabs."""
        scope_where = "TRUE" if include_vaults else "scope NOT LIKE 'PRIVATE:%%'"
        platforms: dict[str, dict[str, Any]] = {}
        for p in ("whatsapp", "messenger", "signal"):
            platforms[p] = {
                "platform": p,
                "messages_total": 0,
                "household_count": 0,
                "vault_count": 0,
                "text_count": 0,
                "voice_count": 0,
                "image_count": 0,
                "compressed_count": 0,
                "uncompressed_count": 0,
                "unique_chats": 0,
                "digests_total": 0,
                "digests_action_today": 0,
                "earliest": None,
                "latest": None,
                "top_chats": [],
            }
        with self._tx() as cur:
            cur.execute(
                f"""
                SELECT platform,
                       COUNT(*),
                       COUNT(*) FILTER (WHERE scope = 'HOUSEHOLD'),
                       COUNT(*) FILTER (WHERE scope LIKE 'PRIVATE:%%'),
                       COUNT(*) FILTER (WHERE kind = 'text'),
                       COUNT(*) FILTER (WHERE kind = 'voice'),
                       COUNT(*) FILTER (WHERE kind = 'image'),
                       COUNT(*) FILTER (WHERE compressed_to_l2 = TRUE),
                       COUNT(*) FILTER (WHERE compressed_to_l2 = FALSE),
                       COUNT(DISTINCT COALESCE(canonical_chat_id, chat_id)),
                       MIN(sent_at),
                       MAX(sent_at)
                FROM messages_archive
                WHERE {scope_where}
                GROUP BY platform
                """
            )
            for r in cur.fetchall():
                p = str(r[0])
                if p not in platforms:
                    continue
                platforms[p].update(
                    {
                        "messages_total": int(r[1] or 0),
                        "household_count": int(r[2] or 0),
                        "vault_count": int(r[3] or 0) if include_vaults else 0,
                        "text_count": int(r[4] or 0),
                        "voice_count": int(r[5] or 0),
                        "image_count": int(r[6] or 0),
                        "compressed_count": int(r[7] or 0),
                        "uncompressed_count": int(r[8] or 0),
                        "unique_chats": int(r[9] or 0),
                        "earliest": r[10].isoformat() if r[10] else None,
                        "latest": r[11].isoformat() if r[11] else None,
                    }
                )
            cur.execute(
                f"""
                SELECT platform,
                       COUNT(*),
                       COUNT(*) FILTER (
                           WHERE action_today = TRUE
                             AND status = 'active'
                             AND (recurrence <> 'none' OR expires_at IS NULL OR expires_at >= NOW())
                             AND (snoozed_until IS NULL OR snoozed_until <= NOW())
                       )
                FROM message_digests
                WHERE {scope_where}
                GROUP BY platform
                """
            )
            for r in cur.fetchall():
                p = str(r[0])
                if p in platforms:
                    platforms[p]["digests_total"] = int(r[1] or 0)
                    platforms[p]["digests_action_today"] = int(r[2] or 0)

            for p in ("whatsapp", "messenger", "signal"):
                cur.execute(
                    f"""
                    SELECT chat_name, COUNT(*), MAX(sent_at), MAX(scope)
                    FROM messages_archive
                    WHERE platform = %s AND {scope_where}
                    GROUP BY chat_name
                    ORDER BY COUNT(*) DESC, MAX(sent_at) DESC
                    LIMIT 12
                    """,
                    (p,),
                )
                platforms[p]["top_chats"] = [
                    {
                        "chat_name": r[0],
                        "count": int(r[1]),
                        "latest": r[2].isoformat() if r[2] else None,
                        "scope": str(r[3] or "HOUSEHOLD"),
                    }
                    for r in cur.fetchall()
                ]
        return platforms

    def admin_delete_chat_messages(
        self,
        *,
        platform: str,
        chat_name: str = "",
        dry_run: bool = True,
        include_vaults: bool = False,
        include_l2: bool = False,
    ) -> dict[str, Any]:
        """Preview or delete archived messages & digests (and optionally linked L2) for a platform/chat, preserving logins."""
        plat = (platform or "").strip().lower()
        if plat not in ("whatsapp", "messenger", "signal", "all"):
            raise ValueError("Platforma musi być jedną z: whatsapp, messenger, signal, all")
        cname = (chat_name or "").strip()

        clauses: list[str] = [] if include_vaults else ["scope NOT LIKE 'PRIVATE:%%'"]
        params: list[Any] = []
        if plat != "all":
            clauses.append("platform = %s")
            params.append(plat)
        if cname:
            clauses.append("chat_name = %s")
            params.append(cname)
        where = " AND ".join(clauses) if clauses else "TRUE"

        l2_n = 0
        with self._tx() as cur:
            if dry_run:
                cur.execute(f"SELECT COUNT(*) FROM messages_archive WHERE {where}", tuple(params))
                m_n = int(cur.fetchone()[0])
                cur.execute(f"SELECT COUNT(*) FROM message_digests WHERE {where}", tuple(params))
                d_n = int(cur.fetchone()[0])
                if include_l2:
                    cur.execute(
                        f"SELECT COUNT(DISTINCT l2_session_id) FROM messages_archive WHERE {where} AND l2_session_id IS NOT NULL",
                        tuple(params),
                    )
                    l2_n = int(cur.fetchone()[0])
            else:
                l2_sids: list[str] = []
                if include_l2:
                    cur.execute(
                        f"SELECT DISTINCT l2_session_id FROM messages_archive WHERE {where} AND l2_session_id IS NOT NULL",
                        tuple(params),
                    )
                    l2_sids = [str(r[0]) for r in cur.fetchall() if r[0]]
                cur.execute(f"DELETE FROM messages_archive WHERE {where}", tuple(params))
                m_n = int(cur.rowcount)
                cur.execute(f"DELETE FROM message_digests WHERE {where}", tuple(params))
                d_n = int(cur.rowcount)
                if l2_sids:
                    cur.execute("UPDATE memory_l1 SET session_id = NULL WHERE session_id = ANY(%s)", (l2_sids,))
                    cur.execute("UPDATE messages_archive SET l2_session_id = NULL, compressed_to_l2 = FALSE WHERE l2_session_id = ANY(%s)", (l2_sids,))
                    cur.execute("DELETE FROM memory_l2 WHERE session_id = ANY(%s)", (l2_sids,))
                    l2_n = int(cur.rowcount)
        return {
            "dry_run": dry_run,
            "platform": plat,
            "chat_name": cname or None,
            "include_vaults": bool(include_vaults),
            "include_l2": bool(include_l2),
            "messages": m_n,
            "digests": d_n,
            "l2": l2_n,
            "total": m_n + d_n + l2_n,
            "chat_logins_preserved": True,
        }

    def admin_bridge_paired_accounts(self) -> dict[str, list[dict[str, Any]]]:
        """Read structured paired-account status directly from mautrix_whatsapp and mautrix_meta DBs (read-only)."""
        import psycopg2  # noqa: PLC0415

        out: dict[str, list[dict[str, Any]]] = {"whatsapp": [], "messenger": []}
        for platform, dbname in (("whatsapp", "mautrix_whatsapp"), ("messenger", "mautrix_meta")):
            bridge_dsn = re.sub(r"/[^/?]+(\?|$)", f"/{dbname}\\1", self.dsn)
            conn = None
            try:
                conn = psycopg2.connect(bridge_dsn, connect_timeout=2)
                conn.set_session(readonly=True, autocommit=True)
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT ul.user_mxid,
                               ul.id,
                               ul.remote_name,
                               ul.remote_profile,
                               COUNT(DISTINCT up.portal_id) AS portal_count
                        FROM user_login ul
                        LEFT JOIN user_portal up
                          ON up.bridge_id = ul.bridge_id
                         AND up.user_mxid = ul.user_mxid
                         AND up.login_id = ul.id
                        GROUP BY ul.user_mxid, ul.id, ul.remote_name, ul.remote_profile
                        ORDER BY ul.user_mxid, ul.id
                        """
                    )
                    for r in cur.fetchall():
                        mxid = str(r[0] or "")
                        owner = mxid.lstrip("@").split(":", 1)[0] if mxid else "?"
                        prof = r[3] if isinstance(r[3], dict) else {}
                        phone = str(prof.get("phone") or "").strip()
                        out[platform].append(
                            {
                                "owner": owner,
                                "user_mxid": mxid,
                                "login_id": str(r[1] or ""),
                                "remote_name": str(r[2] or prof.get("name") or owner),
                                "phone": phone,
                                "bridged_chats": int(r[4] or 0),
                                "connected": True,
                            }
                        )
            except Exception as exc:
                log.debug("Could not inspect %s paired logins: %s", dbname, exc)
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
        return out

    def list_bridge_backfill_targets(
        self,
        resident_phones: Mapping[str, str] | None = None,
        *,
        include_vaults: bool = False,
    ) -> list[dict[str, Any]]:
        """List all backfillable WhatsApp & Messenger chats (groups + 1:1 DMs) directly from bridge DBs + archive stats.

        Enriches 1:1 chats with Alfred's Persons Directory (`person_id`, `person_name`, `peer_phone`),
        labels unnamed Messenger groups using participant display names, and joins `messages_archive` counts
        so the Admin UI can filter by messenger, group, or 1:1 person and run targeted per-chat backfill.
        """
        from .message_bridges import resolve_chat_scope  # noqa: PLC0415

        reg = self.load_persons()
        lid_map = self.load_whatsapp_lid_map()
        res_ids = self.load_resident_bridge_identifiers(resident_phones or {})

        # 1. Load chat scope overrides + existing messages_archive stats per room_id / canonical_chat_id
        overrides: dict[tuple[str, str], str] = {}
        arch_by_room: dict[tuple[str, str], dict[str, Any]] = {}
        arch_by_canon: dict[tuple[str, str], dict[str, Any]] = {}
        with self._tx() as cur:
            try:
                cur.execute("SELECT platform, chat_id, scope FROM chat_scope_overrides")
                for pl, cid, sc in cur.fetchall():
                    overrides[(str(pl).lower(), str(cid))] = str(sc)
            except Exception:
                pass
            cur.execute(
                """
                SELECT platform,
                       chat_id,
                       COALESCE(canonical_chat_id, chat_id) AS canon_id,
                       MAX(chat_name) AS chat_name,
                       BOOL_OR(is_group) AS is_group,
                       MIN(CASE WHEN scope = 'HOUSEHOLD' THEN '0' ELSE '1' || scope END) AS scope_sort,
                       MAX(scope) AS scope_any,
                       COUNT(DISTINCT msg_id) AS msg_cnt,
                       MIN(sent_at) AS min_sent,
                       MAX(sent_at) AS max_sent
                FROM messages_archive
                WHERE platform IN ('whatsapp', 'messenger')
                GROUP BY platform, chat_id, COALESCE(canonical_chat_id, chat_id)
                """
            )
            for r in cur.fetchall():
                pl = str(r[0]).lower()
                cid = str(r[1])
                canon = str(r[2])
                eff_sc = "HOUSEHOLD" if r[5] == "0" else str(r[6] or "HOUSEHOLD")
                rec = {
                    "chat_name": str(r[3] or ""),
                    "is_group": bool(r[4]),
                    "scope": eff_sc,
                    "msg_count": int(r[7] or 0),
                    "oldest_at": r[8].isoformat() if r[8] else None,
                    "newest_at": r[9].isoformat() if r[9] else None,
                }
                arch_by_room[(pl, cid)] = rec
                prev = arch_by_canon.get((pl, canon))
                if prev is None or rec["msg_count"] > prev["msg_count"]:
                    arch_by_canon[(pl, canon)] = rec

        def _mautrix_ts_iso(raw_ts: Any) -> str | None:
            if raw_ts is None:
                return None
            try:
                v = float(raw_ts)
                if v <= 0:
                    return None
                if v > 1e14:
                    v /= 1e9
                elif v > 1e11:
                    v /= 1e3
                return dt.datetime.fromtimestamp(v, tz=dt.timezone.utc).isoformat()
            except Exception:
                return None

        targets: list[dict[str, Any]] = []
        seen_keys: set[tuple[str, str]] = set()

        for platform, dbname in (("whatsapp", "mautrix_whatsapp"), ("messenger", "mautrix_meta")):
            conn = None
            try:
                conn = self._connect_sibling_db(dbname)
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT p.id,
                               p.receiver,
                               p.mxid,
                               p.name,
                               p.room_type,
                               p.other_user_id,
                               g.name AS ghost_name,
                               g.identifiers AS ghost_ids,
                               ARRAY_REMOVE(ARRAY_AGG(DISTINCT up.user_mxid), NULL) AS owners,
                               COALESCE(ms.msg_cnt, 0) AS bridge_msg_count,
                               ms.min_ts AS bridge_min_ts,
                               ms.max_ts AS bridge_max_ts,
                               ms.senders_preview AS senders_preview
                        FROM portal p
                        LEFT JOIN user_portal up
                          ON up.portal_id = p.id
                         AND up.portal_receiver = p.receiver
                        LEFT JOIN ghost g
                          ON g.id = p.other_user_id
                        LEFT JOIN (
                            SELECT m.room_id,
                                   m.room_receiver,
                                   COUNT(m.rowid) AS msg_cnt,
                                   MIN(m.timestamp) AS min_ts,
                                   MAX(m.timestamp) AS max_ts,
                                   STRING_AGG(DISTINCT NULLIF(COALESCE(NULLIF(sg.name, ''), m.sender_id), ''), ', ') AS senders_preview
                            FROM message m
                            LEFT JOIN ghost sg ON sg.id = m.sender_id
                            GROUP BY m.room_id, m.room_receiver
                        ) ms
                          ON ms.room_id = p.id
                         AND ms.room_receiver = p.receiver
                        WHERE p.mxid IS NOT NULL AND p.mxid <> ''
                        GROUP BY p.id, p.receiver, p.mxid, p.name, p.room_type, p.other_user_id,
                                 g.name, g.identifiers, ms.msg_cnt, ms.min_ts, ms.max_ts, ms.senders_preview
                        ORDER BY COALESCE(ms.msg_cnt, 0) DESC, p.name ASC
                        """
                    )
                    for row in cur.fetchall():
                        portal_id = str(row[0] or "").strip()
                        receiver = str(row[1] or "").strip()
                        mxid = str(row[2] or "").strip()
                        if not mxid or (platform, mxid) in seen_keys:
                            continue
                        seen_keys.add((platform, mxid))

                        raw_name = str(row[3] or "").strip()
                        room_type = str(row[4] or "").strip().lower()
                        other_uid = str(row[5] or "").strip()
                        ghost_name = str(row[6] or "").strip()
                        ghost_ids = row[7] if isinstance(row[7], list) else []
                        raw_owners = [str(o) for o in (row[8] or []) if o]
                        owners = sorted(
                            {
                                o.lstrip("@").split(":", 1)[0].strip().lower()
                                for o in raw_owners
                                if o.strip()
                            }
                        )
                        if not owners and receiver:
                            # Fallback owner inference from receiver phone / login
                            rec_dig = re.sub(r"\D+", "", receiver)
                            for res_name, ph in (resident_phones or {}).items():
                                p_dig = re.sub(r"\D+", "", str(ph or ""))
                                if rec_dig and p_dig and rec_dig.endswith(p_dig[-9:]):
                                    owners = [res_name.strip().lower()]
                                    break
                        primary_owner = owners[0] if owners else "przemek"

                        bridge_cnt = int(row[9] or 0)
                        bridge_oldest = _mautrix_ts_iso(row[10])
                        bridge_newest = _mautrix_ts_iso(row[11])
                        senders_preview = str(row[12] or "").strip()

                        # Classify group vs 1:1 DM accurately
                        if room_type == "dm":
                            is_group = False
                        elif room_type in ("group", "group_dm", "space"):
                            is_group = True
                        elif platform == "whatsapp":
                            is_group = "@g.us" in portal_id or (not other_uid and "@lid" not in portal_id and "@s.whatsapp.net" not in portal_id)
                        else:
                            is_group = not bool(other_uid)

                        # Resolve peer phone / person for 1:1 DMs
                        peer_phone = ""
                        if not is_group:
                            for cand in (other_uid, portal_id.split("@", 1)[0]):
                                if not cand:
                                    continue
                                mapped = lid_map.get(cand) or lid_map.get(cand.removeprefix("lid-"))
                                if mapped:
                                    peer_phone = f"+{mapped}" if not str(mapped).startswith("+") else str(mapped)
                                    break
                            if not peer_phone:
                                for gid_item in ghost_ids:
                                    s_gid = str(gid_item or "")
                                    if s_gid.startswith("tel:"):
                                        peer_phone = s_gid[4:].strip()
                                        break
                                if not peer_phone and platform == "whatsapp":
                                    dig = re.sub(r"\D+", "", other_uid or portal_id)
                                    if 9 <= len(dig) <= 13 and "lid" not in other_uid.lower() and "@lid" not in portal_id.lower():
                                        peer_phone = f"+{dig}"

                        person_id: str | None = None
                        person_name: str | None = None
                        if not is_group:
                            clean_candidate = re.sub(r"\s*\(WA\)\s*$", "", raw_name or ghost_name, flags=re.IGNORECASE).strip()
                            prof = reg.resolve_contact(
                                platform=platform,
                                sender_id=other_uid or portal_id,
                                sender_name=clean_candidate or raw_name or ghost_name,
                                phone=peer_phone,
                            )
                            if prof is not None:
                                person_id = prof.person_id
                                person_name = prof.display_name
                                if not peer_phone and prof.phone_number:
                                    peer_phone = prof.phone_number

                        # Match archive stats by exact Matrix room_id (fallback canonical ID)
                        arch = arch_by_room.get((platform, mxid))
                        if arch is None and not is_group and person_id in ("przemek", "marta") and primary_owner in ("przemek", "marta") and person_id != primary_owner:
                            arch = arch_by_canon.get((platform, f"dm:{platform}:marta+przemek"))
                        if arch is None and portal_id:
                            arch = arch_by_canon.get((platform, f"{platform}:{portal_id}"))

                        # Human-readable chat label
                        if is_group:
                            if raw_name:
                                chat_name = raw_name
                            elif senders_preview:
                                clean_senders = reg.replace_known_phones_in_text(senders_preview)
                                parts = [p.strip() for p in clean_senders.split(",") if p.strip()]
                                chat_name = "Grupa: " + ", ".join(parts[:4]) + (f" +{len(parts) - 4}" if len(parts) > 4 else "")
                            elif arch and arch.get("chat_name"):
                                chat_name = arch["chat_name"]
                            else:
                                chat_name = f"Grupa ({portal_id[:20]})"
                        else:
                            if person_name:
                                chat_name = person_name
                            elif raw_name:
                                chat_name = reg.replace_known_phones_in_text(raw_name)
                            elif ghost_name:
                                chat_name = reg.replace_known_phones_in_text(ghost_name)
                            elif peer_phone:
                                chat_name = peer_phone
                            else:
                                chat_name = other_uid or portal_id

                        # Determine effective scope (override > archived > rule-based)
                        ov_scope = overrides.get((platform, mxid))
                        if not ov_scope and not is_group and person_id in ("przemek", "marta") and primary_owner in ("przemek", "marta") and person_id != primary_owner:
                            ov_scope = overrides.get((platform, f"dm:{platform}:marta+przemek"))
                        if ov_scope:
                            eff_scope = ov_scope
                        elif arch and arch.get("scope"):
                            eff_scope = str(arch["scope"])
                        else:
                            member_tokens = [f"@{o}:alfred.local" for o in (owners or [primary_owner])]
                            if other_uid:
                                member_tokens.append(other_uid)
                            if peer_phone:
                                member_tokens.append(peer_phone)
                            if portal_id:
                                member_tokens.append(portal_id)
                            if person_id:
                                member_tokens.append(f"@{person_id}:alfred.local")
                            if senders_preview:
                                member_tokens.append(senders_preview)
                            eff_scope = resolve_chat_scope(
                                owner_user_id=primary_owner,
                                member_ids=member_tokens,
                                chat_name=chat_name,
                                is_group=is_group,
                                resident_identifiers=res_ids,
                                override_scope=None,
                            )

                        if (not include_vaults) and eff_scope.startswith("PRIVATE:"):
                            continue

                        arch_cnt = int(arch["msg_count"]) if arch else 0
                        targets.append(
                            {
                                "platform": platform,
                                "chat_id": mxid,
                                "room_id": mxid,
                                "remote_id": portal_id,
                                "chat_name": chat_name,
                                "raw_name": raw_name or ghost_name,
                                "is_group": is_group,
                                "chat_type": "group" if is_group else "dm",
                                "owner": primary_owner,
                                "owners": owners or [primary_owner],
                                "scope": eff_scope,
                                "person_id": person_id,
                                "person_name": person_name,
                                "peer_phone": peer_phone or None,
                                "peer_remote_id": other_uid or None,
                                "participants_preview": reg.replace_known_phones_in_text(senders_preview)[:180] if senders_preview else "",
                                "bridge_msg_count": bridge_cnt,
                                "bridge_oldest_at": bridge_oldest,
                                "bridge_newest_at": bridge_newest,
                                "archived_msg_count": arch_cnt,
                                "archived_oldest_at": arch["oldest_at"] if arch else None,
                                "archived_newest_at": arch["newest_at"] if arch else None,
                                "missing_estimate": max(0, bridge_cnt - arch_cnt),
                            }
                        )
            except Exception as exc:
                log.warning("Could not inspect %s portals for backfill targets: %s", dbname, exc)
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass

        # Include any WhatsApp/Messenger chats already in messages_archive that were missing from live portal DB
        for (pl, cid), rec in arch_by_room.items():
            if (pl, cid) in seen_keys:
                continue
            if (not include_vaults) and str(rec.get("scope") or "").startswith("PRIVATE:"):
                continue
            is_grp = bool(rec.get("is_group"))
            cname = str(rec.get("chat_name") or cid)
            pid_m: str | None = None
            pname_m: str | None = None
            if not is_grp:
                prof = reg.resolve_contact(platform=pl, sender_id=cid, sender_name=cname)
                if prof is not None:
                    pid_m = prof.person_id
                    pname_m = prof.display_name
            targets.append(
                {
                    "platform": pl,
                    "chat_id": cid,
                    "room_id": cid if cid.startswith("!") else None,
                    "remote_id": cid,
                    "chat_name": pname_m or cname,
                    "raw_name": cname,
                    "is_group": is_grp,
                    "chat_type": "group" if is_grp else "dm",
                    "owner": "przemek",
                    "owners": ["przemek"],
                    "scope": str(rec.get("scope") or "HOUSEHOLD"),
                    "person_id": pid_m,
                    "person_name": pname_m,
                    "peer_phone": None,
                    "peer_remote_id": None,
                    "participants_preview": "",
                    "bridge_msg_count": None,
                    "bridge_oldest_at": None,
                    "bridge_newest_at": None,
                    "archived_msg_count": int(rec.get("msg_count") or 0),
                    "archived_oldest_at": rec.get("oldest_at"),
                    "archived_newest_at": rec.get("newest_at"),
                    "missing_estimate": 0,
                }
            )

        targets.sort(
            key=lambda x: (
                -(int(x.get("bridge_msg_count") or 0)),
                -(int(x.get("archived_msg_count") or 0)),
                str(x.get("chat_name") or "").lower(),
            )
        )
        return targets

    def admin_browse_memory(
        self,
        layer: str,
        *,
        limit: int = 50,
        zone: str | None = None,
        query: str = "",
        include_vaults: bool = False,
        scope_filter: str = "",
        date_from: str = "",
        date_to: str = "",
    ) -> list[dict[str, Any]]:
        """Browse memory records for administration (strictly excludes vaults unless `include_vaults=True` in debug mode)."""
        lim = max(1, min(int(limit), 200))
        q = (query or "").strip()
        z = (zone or "").strip()
        sf = (scope_filter or "").strip()
        df_s = (date_from or "").strip()[:10]
        dt_s = (date_to or "").strip()[:10]
        if df_s and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", df_s):
            df_s = ""
        if dt_s and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", dt_s):
            dt_s = ""

        def _apply_date_clause(clauses: list[str], params: list[Any], col_expr: str) -> None:
            if df_s:
                clauses.append(f"({col_expr})::date >= %s::date")
                params.append(df_s)
            if dt_s:
                clauses.append(f"({col_expr})::date <= %s::date")
                params.append(dt_s)

        def _csv_vals(raw: str | None, *, lower: bool = False) -> list[str]:
            s = (raw or "").strip()
            if not s or s.lower() in ("all", "wszyscy", "wszystkie"):
                return []
            out: list[str] = []
            for p in s.split(","):
                v = p.strip()
                if not v or v.lower() == "all":
                    continue
                if lower:
                    v = v.lower()
                if v not in out:
                    out.append(v)
            return out

        z_vals = _csv_vals(z)
        sf_vals = _csv_vals(sf)

        def _apply_scope_clause(clauses: list[str], params: list[Any], col: str = "scope", flags_col: str | None = None) -> None:
            if not include_vaults:
                clauses.append(f"{col} NOT LIKE 'PRIVATE:%%'")
                if flags_col:
                    clauses.append(f"NOT ('SECRET' = ANY({flags_col}))")
                flag_vals = [
                    t.split(":", 1)[1].strip().upper()
                    for t in sf_vals
                    if t.startswith("FLAG:") and t.split(":", 1)[1].strip().upper() in ("PUBLIC", "RELATIVES", "CARETAKER", "HIDE_FROM_CHILDREN")
                ]
                if flag_vals and flags_col:
                    clauses.append(f"{flags_col} && %s::text[]")
                    params.append(flag_vals)
                return
            if not sf_vals:
                return
            or_parts: list[str] = []
            exact_scopes = [t for t in sf_vals if t == "HOUSEHOLD" or t.startswith("PRIVATE:")]
            if exact_scopes:
                or_parts.append(f"{col} = ANY(%s)")
                params.append(exact_scopes)
            if "VAULTS" in sf_vals:
                if flags_col:
                    or_parts.append(f"({col} LIKE 'PRIVATE:%%' OR 'SECRET' = ANY({flags_col}))")
                else:
                    or_parts.append(f"{col} LIKE 'PRIVATE:%%'")
            flag_vals = [
                t.split(":", 1)[1].strip().upper()
                for t in sf_vals
                if t.startswith("FLAG:") and t.split(":", 1)[1].strip().upper() in ("PUBLIC", "RELATIVES", "CARETAKER", "HIDE_FROM_CHILDREN", "SECRET")
            ]
            if flag_vals and flags_col:
                or_parts.append(f"{flags_col} && %s::text[]")
                params.append(flag_vals)
            if or_parts:
                clauses.append("(" + " OR ".join(or_parts) + ")")

        # Support exact cross-layer lineage & directory queries: "fact:<id>", "session:<session_id>", "person:<person_id>"
        fact_filter_id: int | None = None
        session_filter_id: str | None = None
        person_filter_id: str | None = None
        person_filter_terms: list[str] = []
        if q.lower().startswith("fact:"):
            raw_fid = q.split(":", 1)[1].strip()
            if raw_fid.isdigit():
                fact_filter_id = int(raw_fid)
        elif q.lower().startswith("session:"):
            raw_sid = q.split(":", 1)[1].strip()
            if raw_sid:
                session_filter_id = raw_sid
        elif q.lower().startswith("person:"):
            raw_pid = q.split(":", 1)[1].strip().lower()
            if raw_pid:
                person_filter_id = raw_pid
                prof = self.load_persons().get(raw_pid)
                terms: list[str] = [raw_pid]
                if prof is not None:
                    terms.append(prof.display_name)
                    terms.extend(prof.aliases)
                    terms.extend(prof.messenger_names)
                person_filter_terms = list(dict.fromkeys(t.strip() for t in terms if t and t.strip()))

        with self._tx() as cur:
            if layer == "l1":
                clauses = ["TRUE"]
                params: list[Any] = []
                _apply_scope_clause(clauses, params, col="scope", flags_col="flags")
                _apply_date_clause(clauses, params, "ts")
                if z_vals:
                    clauses.append("zone = ANY(%s)")
                    params.append(z_vals)
                if fact_filter_id is not None:
                    clauses.append("session_id IN (SELECT l2_session_id FROM memory_l3_sources WHERE fact_id = %s)")
                    params.append(fact_filter_id)
                elif session_filter_id is not None:
                    clauses.append("session_id = %s")
                    params.append(session_filter_id)
                elif person_filter_id is not None:
                    clauses.append("LOWER(speaker) = ANY(%s)")
                    params.append([t.lower() for t in person_filter_terms])
                elif q:
                    clauses.append("(text ILIKE %s OR coalesce(text_refined, '') ILIKE %s OR speaker ILIKE %s OR coalesce(session_id, '') ILIKE %s)")
                    params.extend([f"%{q}%", f"%{q}%", f"%{q}%", f"%{q}%"])
                params.append(lim)
                cur.execute(
                    f"""
                    SELECT utterance_id, zone, speaker, text, text_refined, stt_model_fast, stt_model_refined,
                           confidence, priority, node_id, audio_duration_ms, ts, session_id,
                           scope, flags, hidden_from
                    FROM memory_l1
                    WHERE {' AND '.join(clauses)}
                    ORDER BY ts DESC LIMIT %s
                    """,
                    tuple(params),
                )
                return [
                    {
                        "id": int(r[0]),
                        "zone": r[1],
                        "speaker": r[2],
                        "text": r[3],
                        "text_refined": r[4],
                        "stt_fast": r[5],
                        "stt_refined": r[6],
                        "confidence": float(r[7]) if r[7] is not None else None,
                        "priority": r[8],
                        "node_id": r[9],
                        "duration_ms": int(r[10]) if r[10] is not None else None,
                        "ts": r[11].isoformat() if r[11] else None,
                        "session_id": r[12],
                        "scope": str(r[13] or "HOUSEHOLD"),
                        "flags": list(r[14] or []),
                        "hidden_from": list(r[15] or []),
                    }
                    for r in cur.fetchall()
                ]

            if layer == "l2":
                clauses = ["TRUE"]
                params = []
                _apply_scope_clause(clauses, params, col="m.scope", flags_col="m.flags")
                _apply_date_clause(clauses, params, "m.updated_at")
                if z_vals:
                    clauses.append("m.zone = ANY(%s)")
                    params.append(z_vals)
                if fact_filter_id is not None:
                    clauses.append("m.session_id IN (SELECT l2_session_id FROM memory_l3_sources WHERE fact_id = %s)")
                    params.append(fact_filter_id)
                elif session_filter_id is not None:
                    clauses.append("m.session_id = %s")
                    params.append(session_filter_id)
                elif person_filter_id is not None:
                    like_terms = [f"%{t}%" for t in person_filter_terms]
                    clauses.append(
                        "(EXISTS (SELECT 1 FROM messages_archive ma WHERE ma.l2_session_id = m.session_id AND ma.sender_person_id = %s) "
                        "OR m.participants::text ILIKE ANY(%s))"
                    )
                    params.extend([person_filter_id, like_terms])
                elif q:
                    clauses.append("(m.active_topic ILIKE %s OR m.rolling_summary ILIKE %s OR m.session_id ILIKE %s)")
                    params.extend([f"%{q}%", f"%{q}%", f"%{q}%"])
                params.append(lim)
                ma_priv_sql = "" if include_vaults else "AND ma.scope NOT LIKE 'PRIVATE:%%'"
                l3_priv_sql = "" if include_vaults else "AND f.scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(f.flags))"
                dig_priv_sql = "" if include_vaults else "AND d.scope NOT LIKE 'PRIVATE:%%'"
                cur.execute(
                    f"""
                    SELECT m.session_id, m.zone, m.scope, m.active_topic, m.participants, m.positions, m.rolling_summary,
                           m.started_at, m.updated_at, m.consolidated_at, m.deep_consolidated_at, m.needs_recompress,
                           (m.embedding IS NOT NULL) AS has_embedding,
                           (SELECT COUNT(*) FROM memory_l1 l1 WHERE l1.session_id = m.session_id) AS l1_count,
                           (SELECT COUNT(*) FROM messages_archive ma WHERE ma.l2_session_id = m.session_id {ma_priv_sql}) AS chat_msg_count,
                           (SELECT COUNT(DISTINCT s.fact_id)
                            FROM memory_l3_sources s
                            JOIN memory_l3 f ON f.fact_id = s.fact_id
                            WHERE s.l2_session_id = m.session_id {l3_priv_sql}) AS l3_count,
                           m.flags, m.hidden_from,
                           COALESCE(
                               (SELECT array_agg(DISTINCT ma.platform)
                                FROM messages_archive ma
                                WHERE ma.l2_session_id = m.session_id {ma_priv_sql}),
                               '{{}}'::text[]
                           ) AS chat_platforms,
                           (SELECT COUNT(DISTINCT d.digest_id)
                            FROM message_digests d
                            WHERE EXISTS (
                                SELECT 1 FROM messages_archive ma
                                WHERE ma.l2_session_id = m.session_id
                                  AND ma.msg_id = ANY(d.source_msg_ids)
                                  {ma_priv_sql}
                            ) {dig_priv_sql}) AS digest_count,
                           m.created_at
                    FROM memory_l2 m
                    WHERE {' AND '.join(clauses)}
                    ORDER BY m.updated_at DESC LIMIT %s
                    """,
                    tuple(params),
                )
                return [
                    {
                        "id": r[0],
                        "zone": r[1],
                        "scope": str(r[2] or "HOUSEHOLD"),
                        "topic": r[3],
                        "participants": r[4] or [],
                        "positions": r[5] or [],
                        "summary": r[6],
                        "started_at": r[7].isoformat() if r[7] else None,
                        "updated_at": r[8].isoformat() if r[8] else None,
                        "consolidated_at": r[9].isoformat() if r[9] else None,
                        "deep_consolidated_at": r[10].isoformat() if r[10] else None,
                        "needs_recompress": bool(r[11]),
                        "has_embedding": bool(r[12]),
                        "l1_count": int(r[13] or 0),
                        "chat_msg_count": int(r[14] or 0),
                        "l3_count": int(r[15] or 0),
                        "flags": list(r[16] or []),
                        "hidden_from": list(r[17] or []),
                        "chat_platforms": [str(p) for p in (r[18] or []) if p],
                        "digest_count": int(r[19] or 0),
                        "created_at": r[20].isoformat() if r[20] else None,
                    }
                    for r in cur.fetchall()
                ]

            if layer == "l3":
                clauses = ["TRUE"]
                params = []
                _apply_scope_clause(clauses, params, col="f.scope", flags_col="f.flags")
                _apply_date_clause(clauses, params, "COALESCE(f.fact_date, f.source_occurred_at::date, f.created_at::date)")
                if fact_filter_id is not None:
                    clauses.append("f.fact_id = %s")
                    params.append(fact_filter_id)
                elif session_filter_id is not None:
                    clauses.append("EXISTS (SELECT 1 FROM memory_l3_sources s WHERE s.fact_id = f.fact_id AND s.l2_session_id = %s)")
                    params.append(session_filter_id)
                elif person_filter_id is not None:
                    like_terms = [f"%{t}%" for t in person_filter_terms]
                    clauses.append("(f.owner_id = %s OR f.scope = %s OR f.content ILIKE ANY(%s))")
                    params.extend([person_filter_id, f"PRIVATE:{person_filter_id}", like_terms])
                elif q:
                    clauses.append(
                        "(f.content ILIKE %s OR f.category ILIKE %s OR f.source ILIKE %s OR f.scope ILIKE %s "
                        "OR EXISTS (SELECT 1 FROM memory_l3_sources s WHERE s.fact_id = f.fact_id AND s.l2_session_id ILIKE %s))"
                    )
                    params.extend([f"%{q}%", f"%{q}%", f"%{q}%", f"%{q}%", f"%{q}%"])
                params.append(lim)
                ma_priv_sql = "" if include_vaults else "AND ma.scope NOT LIKE 'PRIVATE:%%'"
                l1_priv_sql = "" if include_vaults else "AND l1.scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(l1.flags))"
                cur.execute(
                    f"""
                    SELECT f.fact_id, f.scope, f.category, f.owner_id, f.content, f.source, f.confidence, f.confirmed,
                           f.flags, f.known_to, f.hidden_from, (f.embedding IS NOT NULL) AS has_embedding, f.created_at,
                           COALESCE(
                               (SELECT json_agg(json_build_object(
                                    'session_id', s.l2_session_id,
                                    'zone', m.zone,
                                    'scope', m.scope,
                                    'topic', m.active_topic,
                                    'relation_type', s.relation_type,
                                    'occurred_at', m.updated_at
                                ))
                                FROM memory_l3_sources s
                                JOIN memory_l2 m ON m.session_id = s.l2_session_id
                                WHERE s.fact_id = f.fact_id),
                               '[]'::json
                           ) AS source_l2,
                           (SELECT COUNT(DISTINCT l1.utterance_id)
                            FROM memory_l3_sources s
                            JOIN memory_l1 l1 ON l1.session_id = s.l2_session_id
                            WHERE s.fact_id = f.fact_id {l1_priv_sql}) AS l1_count,
                           (SELECT COUNT(DISTINCT ma.msg_id)
                            FROM memory_l3_sources s
                            JOIN messages_archive ma ON ma.l2_session_id = s.l2_session_id
                            WHERE s.fact_id = f.fact_id {ma_priv_sql}) AS chat_msg_count,
                           COALESCE(
                               (SELECT array_agg(DISTINCT ma.platform)
                                FROM memory_l3_sources s
                                JOIN messages_archive ma ON ma.l2_session_id = s.l2_session_id
                                WHERE s.fact_id = f.fact_id {ma_priv_sql}),
                               '{{}}'::text[]
                           ) AS chat_platforms,
                           COALESCE(
                               f.fact_date,
                               f.source_occurred_at::date,
                               (SELECT MAX(m.updated_at)::date
                                FROM memory_l3_sources s
                                JOIN memory_l2 m ON m.session_id = s.l2_session_id
                                WHERE s.fact_id = f.fact_id),
                               f.created_at::date
                           ) AS eff_fact_date,
                           f.fact_date_source,
                           COALESCE(
                               f.source_occurred_at,
                               (SELECT MAX(m.updated_at)
                                FROM memory_l3_sources s
                                JOIN memory_l2 m ON m.session_id = s.l2_session_id
                                WHERE s.fact_id = f.fact_id)
                           ) AS eff_source_at
                    FROM memory_l3 f
                    WHERE {' AND '.join(clauses)}
                    ORDER BY COALESCE(
                        f.fact_date,
                        f.source_occurred_at::date,
                        (SELECT MAX(m.updated_at)::date
                         FROM memory_l3_sources s
                         JOIN memory_l2 m ON m.session_id = s.l2_session_id
                         WHERE s.fact_id = f.fact_id),
                        f.created_at::date
                    ) DESC, f.created_at DESC
                    LIMIT %s
                    """,
                    tuple(params),
                )
                return [
                    {
                        "id": int(r[0]),
                        "scope": r[1],
                        "category": r[2],
                        "owner_id": r[3],
                        "content": r[4],
                        "source": r[5],
                        "confidence": float(r[6]) if r[6] is not None else 1.0,
                        "confirmed": bool(r[7]),
                        "flags": list(r[8] or []),
                        "known_to": list(r[9] or []),
                        "hidden_from": list(r[10] or []),
                        "has_embedding": bool(r[11]),
                        "created_at": r[12].isoformat() if r[12] else None,
                        "fact_date": r[17].isoformat() if hasattr(r[17], "isoformat") else (str(r[17]) if r[17] else None),
                        "fact_date_source": str(r[18] or "source"),
                        "source_occurred_at": r[19].isoformat() if r[19] else None,
                        "ts": (
                            r[17].isoformat()
                            if hasattr(r[17], "isoformat")
                            else (r[19].isoformat() if r[19] else (r[12].isoformat() if r[12] else None))
                        ),
                        "source_l2": list(r[13] or []),
                        "l1_count": int(r[14] or 0),
                        "chat_msg_count": int(r[15] or 0),
                        "chat_platforms": [str(p) for p in (r[16] or []) if p],
                    }
                    for r in cur.fetchall()
                ]

            if layer == "kg":
                clauses = ["TRUE"]
                params = []
                _apply_scope_clause(clauses, params, col="scope")
                _apply_date_clause(clauses, params, "created_at")
                if person_filter_id is not None:
                    like_terms = [f"%{t}%" for t in person_filter_terms]
                    clauses.append("(subject_name ILIKE ANY(%s) OR object_name ILIKE ANY(%s))")
                    params.extend([like_terms, like_terms])
                elif q:
                    clauses.append("(subject_name ILIKE %s OR predicate ILIKE %s OR object_name ILIKE %s)")
                    params.extend([f"%{q}%", f"%{q}%", f"%{q}%"])
                params.append(lim)
                cur.execute(
                    f"""
                    SELECT relation_id, subject_name, predicate, object_name, scope, created_by, confirmed, created_at
                    FROM kg_relations
                    WHERE {' AND '.join(clauses)}
                    ORDER BY created_at DESC LIMIT %s
                    """,
                    tuple(params),
                )
                return [
                    {
                        "id": int(r[0]),
                        "subject": r[1],
                        "predicate": r[2],
                        "object": r[3],
                        "scope": r[4],
                        "created_by": r[5],
                        "confirmed": bool(r[6]),
                        "ts": r[7].isoformat() if r[7] else None,
                    }
                    for r in cur.fetchall()
                ]

            if layer == "router":
                clauses = ["TRUE"]
                params = []
                _apply_date_clause(clauses, params, "ts")
                if q:
                    clauses.append("(query_text ILIKE %s OR label ILIKE %s)")
                    params.extend([f"%{q}%", f"%{q}%"])
                params.append(lim)
                cur.execute(
                    f"""
                    SELECT id, query_text, label, source, ts
                    FROM router_training_examples
                    WHERE {' AND '.join(clauses)}
                    ORDER BY ts DESC LIMIT %s
                    """,
                    tuple(params),
                )
                return [
                    {
                        "id": int(r[0]),
                        "query": r[1],
                        "label": r[2],
                        "source": r[3],
                        "ts": r[4].isoformat() if r[4] else None,
                    }
                    for r in cur.fetchall()
                ]

            if layer == "messages":
                clauses = ["TRUE"]
                params = []
                _apply_scope_clause(clauses, params, col="scope", flags_col="flags")
                _apply_date_clause(clauses, params, "sent_at")
                if fact_filter_id is not None:
                    clauses.append("l2_session_id IN (SELECT l2_session_id FROM memory_l3_sources WHERE fact_id = %s)")
                    params.append(fact_filter_id)
                elif session_filter_id is not None:
                    clauses.append("l2_session_id = %s")
                    params.append(session_filter_id)
                elif person_filter_id is not None:
                    clauses.append("sender_person_id = %s")
                    params.append(person_filter_id)
                elif q.lower().startswith("kind:"):
                    kval = q.split(":", 1)[1].strip().lower()
                    if kval in ("image", "voice", "text"):
                        clauses.append("kind = %s")
                        params.append(kval)
                elif q:
                    clauses.append("(content ILIKE %s OR chat_name ILIKE %s OR sender_name ILIKE %s OR coalesce(l2_session_id, '') ILIKE %s OR coalesce(sender_person_id, '') ILIKE %s)")
                    params.extend([f"%{q}%", f"%{q}%", f"%{q}%", f"%{q}%", f"%{q}%"])
                params.append(lim)
                cur.execute(
                    f"""
                    SELECT msg_id, platform, chat_name, is_group, sender_name, owner_user_id, scope, kind, content, sent_at, l2_session_id, flags, sender_id, sender_person_id, media_url, media_mime, seen_by_owners, COALESCE(canonical_chat_id, chat_id), created_at
                    FROM messages_archive
                    WHERE {' AND '.join(clauses)}
                    ORDER BY sent_at DESC LIMIT %s
                    """,
                    tuple(params),
                )
                return [
                    {
                        "id": int(r[0]),
                        "platform": r[1],
                        "chat_name": r[2],
                        "is_group": bool(r[3]),
                        "sender_name": r[4],
                        "owner_user_id": r[5],
                        "scope": str(r[6] or "HOUSEHOLD"),
                        "kind": r[7],
                        "content": r[8],
                        "sent_at": r[9].isoformat() if r[9] else None,
                        "ts": r[9].isoformat() if r[9] else None,
                        "created_at": r[18].isoformat() if r[18] else None,
                        "l2_session_id": r[10],
                        "flags": list(r[11] or []),
                        "sender_id": r[12],
                        "sender_person_id": r[13],
                        "has_media": bool(r[14] and str(r[14]).startswith("mxc://")),
                        "media_mime": r[15],
                        "seen_by_owners": sorted(str(x) for x in (r[16] or []) if x) or ([str(r[5])] if r[5] else []),
                        "canonical_chat_id": str(r[17] or ""),
                    }
                    for r in cur.fetchall()
                ]

            if layer == "digests":
                clauses = ["TRUE"]
                params = []
                _apply_scope_clause(clauses, params, col="scope", flags_col="flags")
                _apply_date_clause(clauses, params, "COALESCE(source_latest_at, created_at)")
                if fact_filter_id is not None:
                    clauses.append(
                        """EXISTS (
                            SELECT 1 FROM messages_archive ma
                            JOIN memory_l3_sources s ON s.l2_session_id = ma.l2_session_id
                            WHERE s.fact_id = %s AND ma.msg_id = ANY(message_digests.source_msg_ids)
                        )"""
                    )
                    params.append(fact_filter_id)
                elif session_filter_id is not None:
                    clauses.append(
                        """EXISTS (
                            SELECT 1 FROM messages_archive ma
                            WHERE ma.l2_session_id = %s AND ma.msg_id = ANY(message_digests.source_msg_ids)
                        )"""
                    )
                    params.append(session_filter_id)
                elif person_filter_id is not None:
                    like_terms = [f"%{t}%" for t in person_filter_terms]
                    clauses.append(
                        """(owner_user_id = %s OR chat_name ILIKE ANY(%s) OR EXISTS (
                            SELECT 1 FROM messages_archive ma
                            WHERE ma.msg_id = ANY(message_digests.source_msg_ids) AND ma.sender_person_id = %s
                        ))"""
                    )
                    params.extend([person_filter_id, like_terms, person_filter_id])
                elif q:
                    clauses.append("(summary ILIKE %s OR chat_name ILIKE %s)")
                    params.extend([f"%{q}%", f"%{q}%"])
                params.append(lim)
                cur.execute(
                    f"""
                    SELECT digest_id, platform, chat_name, owner_user_id, scope, action_today, urgency,
                           summary, deadline, created_at, flags,
                           status, recurrence, expires_at, snoozed_until, source_latest_at
                    FROM message_digests
                    WHERE {' AND '.join(clauses)}
                    ORDER BY
                        CASE WHEN status = 'active' AND action_today THEN 0 WHEN status = 'active' THEN 1 ELSE 2 END,
                        COALESCE(source_latest_at, created_at) DESC
                    LIMIT %s
                    """,
                    tuple(params),
                )
                return [
                    {
                        "id": int(r[0]),
                        "platform": r[1],
                        "chat_name": r[2],
                        "owner_user_id": r[3],
                        "scope": str(r[4] or "HOUSEHOLD"),
                        "action_today": bool(r[5]),
                        "urgency": r[6],
                        "summary": r[7],
                        "deadline": r[8],
                        "ts": (r[15] or r[9]).isoformat() if (r[15] or r[9]) else None,
                        "created_at": r[9].isoformat() if r[9] else None,
                        "flags": list(r[10] or []),
                        "status": str(r[11] or "active"),
                        "recurrence": str(r[12] or "none"),
                        "expires_at": r[13].isoformat() if r[13] else None,
                        "snoozed_until": r[14].isoformat() if r[14] else None,
                        "source_latest_at": r[15].isoformat() if r[15] else None,
                    }
                    for r in cur.fetchall()
                ]
        raise ValueError(f"Unsupported browse layer: {layer!r}")

    def admin_memory_lineage(
        self,
        *,
        layer: str,
        item_id: Any,
        include_vaults: bool = False,
        limit: int = 80,
    ) -> dict[str, Any]:
        """Return full source & derived lineage tree for an L3 fact or L2 thread (L3 <-> L2 <-> L1 / chat messages / digests)."""
        lay = (layer or "").strip().lower()
        if lay not in ("l3", "l2"):
            raise ValueError(f"Podgląd źródeł obsługuje warstwy 'l3' i 'l2' (otrzymano: {layer!r})")
        lim = max(1, min(int(limit), 200))

        l1_vg = "" if include_vaults else " AND scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(flags))"
        l2_vg = "" if include_vaults else " AND m.scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(m.flags))"
        l3_vg = "" if include_vaults else " AND f.scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(f.flags))"
        ma_vg = "" if include_vaults else " AND ma.scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(ma.flags))"
        dig_vg = "" if include_vaults else " AND d.scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(d.flags))"

        def _fetch_l1_and_chats(cur, session_ids: list[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
            if not session_ids:
                return [], [], []
            cur.execute(
                f"""
                SELECT utterance_id, zone, speaker, text, text_refined, stt_model_fast, stt_model_refined,
                       confidence, node_id, ts, session_id, scope, flags
                FROM memory_l1
                WHERE session_id = ANY(%s){l1_vg}
                ORDER BY ts ASC
                LIMIT %s
                """,
                (session_ids, lim),
            )
            l1_list = [
                {
                    "id": int(r[0]),
                    "zone": str(r[1]),
                    "speaker": str(r[2]),
                    "text": str(r[3]),
                    "text_refined": r[4],
                    "stt_fast": r[5],
                    "stt_refined": r[6],
                    "confidence": float(r[7]) if r[7] is not None else None,
                    "node_id": r[8],
                    "ts": r[9].isoformat() if r[9] else None,
                    "session_id": r[10],
                    "scope": str(r[11] or "HOUSEHOLD"),
                    "flags": list(r[12] or []),
                }
                for r in cur.fetchall()
            ]
            cur.execute(
                f"""
                SELECT ma.msg_id, ma.platform, ma.chat_id, ma.chat_name, ma.is_group, ma.sender_name,
                       ma.owner_user_id, ma.scope, ma.flags, ma.kind, ma.content, ma.asr_confidence,
                       ma.sent_at, ma.l2_session_id, ma.media_url, ma.media_mime, ma.sender_person_id
                FROM messages_archive ma
                WHERE ma.l2_session_id = ANY(%s){ma_vg}
                ORDER BY ma.sent_at ASC
                LIMIT %s
                """,
                (session_ids, lim),
            )
            chats_list = [
                {
                    "id": int(r[0]),
                    "platform": str(r[1]),
                    "chat_id": str(r[2]),
                    "chat_name": str(r[3]),
                    "is_group": bool(r[4]),
                    "sender_name": str(r[5]),
                    "owner_user_id": str(r[6]),
                    "scope": str(r[7] or "HOUSEHOLD"),
                    "flags": list(r[8] or []),
                    "kind": str(r[9]),
                    "content": str(r[10]),
                    "asr_confidence": float(r[11]) if r[11] is not None else None,
                    "ts": r[12].isoformat() if r[12] else None,
                    "l2_session_id": r[13],
                    "has_media": bool(r[14] and str(r[14]).startswith("mxc://")),
                    "media_mime": r[15],
                    "sender_person_id": r[16],
                }
                for r in cur.fetchall()
            ]
            msg_ids = [c["id"] for c in chats_list]
            digests_list: list[dict[str, Any]] = []
            if msg_ids:
                cur.execute(
                    f"""
                    SELECT d.digest_id, d.platform, d.chat_name, d.scope, d.flags, d.action_today,
                           d.urgency, d.summary, d.deadline,
                           COALESCE(d.source_latest_at, d.created_at) AS eff_ts,
                           d.created_at
                    FROM message_digests d
                    WHERE d.source_msg_ids && %s::bigint[]{dig_vg}
                    ORDER BY COALESCE(d.source_latest_at, d.created_at) DESC
                    LIMIT 20
                    """,
                    (msg_ids,),
                )
                digests_list = [
                    {
                        "id": int(r[0]),
                        "platform": str(r[1]),
                        "chat_name": str(r[2]),
                        "scope": str(r[3] or "HOUSEHOLD"),
                        "flags": list(r[4] or []),
                        "action_today": bool(r[5]),
                        "urgency": str(r[6]),
                        "summary": str(r[7]),
                        "deadline": r[8],
                        "ts": r[9].isoformat() if r[9] else None,
                        "source_latest_at": r[9].isoformat() if r[9] else None,
                        "created_at": r[10].isoformat() if r[10] else None,
                    }
                    for r in cur.fetchall()
                ]
            return l1_list, chats_list, digests_list

        with self._tx() as cur:
            if lay == "l3":
                fid = int(item_id)
                cur.execute(
                    f"""
                    SELECT f.fact_id, f.scope, f.category, f.owner_id, f.content, f.source, f.confidence,
                           f.confirmed, f.flags, f.known_to, f.hidden_from, f.created_at,
                           COALESCE(
                               f.fact_date,
                               f.source_occurred_at::date,
                               (SELECT MAX(m.updated_at)::date
                                FROM memory_l3_sources s
                                JOIN memory_l2 m ON m.session_id = s.l2_session_id
                                WHERE s.fact_id = f.fact_id),
                               f.created_at::date
                           ) AS eff_fact_date,
                           f.fact_date_source,
                           f.source_occurred_at
                    FROM memory_l3 f
                    WHERE f.fact_id = %s{l3_vg}
                    """,
                    (fid,),
                )
                row = cur.fetchone()
                if not row:
                    raise ValueError(f"Fakt L3 #{fid} nie istnieje lub wymaga trybu Debug")
                eff_fd = row[12].isoformat() if hasattr(row[12], "isoformat") else (str(row[12]) if row[12] else None)
                item = {
                    "id": int(row[0]),
                    "scope": str(row[1]),
                    "category": str(row[2]),
                    "owner_id": str(row[3]),
                    "content": str(row[4]),
                    "source": str(row[5] or ""),
                    "confidence": float(row[6]) if row[6] is not None else 1.0,
                    "confirmed": bool(row[7]),
                    "flags": list(row[8] or []),
                    "known_to": list(row[9] or []),
                    "hidden_from": list(row[10] or []),
                    "created_at": row[11].isoformat() if row[11] else None,
                    "fact_date": eff_fd,
                    "fact_date_source": str(row[13] or "source"),
                    "source_occurred_at": row[14].isoformat() if row[14] else None,
                    "ts": eff_fd or (row[11].isoformat() if row[11] else None),
                }
                cur.execute(
                    f"""
                    SELECT m.session_id, m.zone, m.scope, m.flags, m.active_topic, m.participants,
                           m.rolling_summary, m.started_at, m.updated_at, s.relation_type
                    FROM memory_l3_sources s
                    JOIN memory_l2 m ON m.session_id = s.l2_session_id
                    WHERE s.fact_id = %s{l2_vg}
                    ORDER BY m.updated_at DESC
                    """,
                    (fid,),
                )
                l2_threads = [
                    {
                        "id": str(r[0]),
                        "session_id": str(r[0]),
                        "zone": str(r[1]),
                        "scope": str(r[2] or "HOUSEHOLD"),
                        "flags": list(r[3] or []),
                        "topic": str(r[4] or ""),
                        "participants": r[5] or [],
                        "summary": str(r[6] or ""),
                        "started_at": r[7].isoformat() if r[7] else None,
                        "updated_at": r[8].isoformat() if r[8] else None,
                        "relation_type": str(r[9] or "extracted"),
                    }
                    for r in cur.fetchall()
                ]
                sids = [t["session_id"] for t in l2_threads]
                l1_list, chats_list, digests_list = _fetch_l1_and_chats(cur, sids)

                # Helpful fallback hint when legacy/manual L3 fact has no memory_l3_sources rows yet
                inferred_l2: list[dict[str, Any]] = []
                inferred_chats: list[dict[str, Any]] = []
                if not l2_threads:
                    # Try matching key words from source or content
                    tokens = [w for w in re.findall(r"[A-Za-zĄĆĘŁŃÓŚŹŻąćęłńóśźż0-9]{4,}", item["content"]) if w.lower() not in ("jest", "oraz", "będzie", "może", "przez", "który", "która")][:4]
                    if tokens:
                        pats = [f"%{t}%" for t in tokens]
                        cur.execute(
                            f"""
                            SELECT m.session_id, m.zone, m.scope, m.active_topic, m.updated_at
                            FROM memory_l2 m
                            WHERE (m.active_topic ILIKE ANY(%s) OR m.rolling_summary ILIKE ANY(%s)){l2_vg}
                            ORDER BY m.updated_at DESC
                            LIMIT 5
                            """,
                            (pats, pats),
                        )
                        inferred_l2 = [
                            {"id": str(r[0]), "session_id": str(r[0]), "zone": str(r[1]), "scope": str(r[2]), "topic": str(r[3]), "updated_at": r[4].isoformat() if r[4] else None}
                            for r in cur.fetchall()
                        ]
                        cur.execute(
                            f"""
                            SELECT ma.msg_id, ma.platform, ma.chat_name, ma.sender_name, ma.scope, ma.content, ma.sent_at
                            FROM messages_archive ma
                            WHERE (ma.content ILIKE ANY(%s) OR ma.chat_name ILIKE ANY(%s)){ma_vg}
                            ORDER BY ma.sent_at DESC
                            LIMIT 5
                            """,
                            (pats, pats),
                        )
                        inferred_chats = [
                            {"id": int(r[0]), "platform": str(r[1]), "chat_name": str(r[2]), "sender_name": str(r[3]), "scope": str(r[4]), "content": str(r[5]), "ts": r[6].isoformat() if r[6] else None}
                            for r in cur.fetchall()
                        ]
                return {
                    "layer": "l3",
                    "item": item,
                    "l2_threads": l2_threads,
                    "l1_utterances": l1_list,
                    "chat_messages": chats_list,
                    "digests": digests_list,
                    "l3_facts": [],
                    "inferred_l2": inferred_l2,
                    "inferred_chats": inferred_chats,
                    "filter_token": f"fact:{fid}",
                    "counts": {
                        "l2": len(l2_threads),
                        "l1": len(l1_list),
                        "messages": len(chats_list),
                        "digests": len(digests_list),
                    },
                }

            # lay == "l2"
            sid = str(item_id).strip()
            cur.execute(
                f"""
                SELECT m.session_id, m.zone, m.scope, m.flags, m.hidden_from, m.active_topic,
                       m.participants, m.positions, m.rolling_summary, m.started_at, m.updated_at,
                       m.consolidated_at, m.deep_consolidated_at, m.needs_recompress, m.created_at
                FROM memory_l2 m
                WHERE m.session_id = %s{l2_vg}
                """,
                (sid,),
            )
            row = cur.fetchone()
            if not row:
                raise ValueError(f"Wątek L2 {sid!r} nie istnieje lub wymaga trybu Debug")
            item = {
                "id": str(row[0]),
                "session_id": str(row[0]),
                "zone": str(row[1]),
                "scope": str(row[2] or "HOUSEHOLD"),
                "flags": list(row[3] or []),
                "hidden_from": list(row[4] or []),
                "topic": str(row[5] or ""),
                "participants": row[6] or [],
                "positions": row[7] or [],
                "summary": str(row[8] or ""),
                "started_at": row[9].isoformat() if row[9] else None,
                "updated_at": row[10].isoformat() if row[10] else None,
                "consolidated_at": row[11].isoformat() if row[11] else None,
                "deep_consolidated_at": row[12].isoformat() if row[12] else None,
                "needs_recompress": bool(row[13]),
                "created_at": row[14].isoformat() if row[14] else None,
            }
            l1_list, chats_list, digests_list = _fetch_l1_and_chats(cur, [sid])
            cur.execute(
                f"""
                SELECT f.fact_id, f.scope, f.category, f.content, f.confidence, f.confirmed,
                       f.flags, f.created_at, s.relation_type,
                       COALESCE(f.fact_date, f.source_occurred_at::date, f.created_at::date) AS eff_fact_date,
                       f.fact_date_source, f.source_occurred_at
                FROM memory_l3_sources s
                JOIN memory_l3 f ON f.fact_id = s.fact_id
                WHERE s.l2_session_id = %s{l3_vg}
                ORDER BY COALESCE(f.fact_date, f.source_occurred_at::date, f.created_at::date) DESC, f.created_at DESC
                LIMIT %s
                """,
                (sid, lim),
            )
            l3_facts = [
                {
                    "id": int(r[0]),
                    "scope": str(r[1]),
                    "category": str(r[2]),
                    "content": str(r[3]),
                    "confidence": float(r[4]) if r[4] is not None else 1.0,
                    "confirmed": bool(r[5]),
                    "flags": list(r[6] or []),
                    "ts": r[9].isoformat() if r[9] else (r[7].isoformat() if r[7] else None),
                    "fact_date": r[9].isoformat() if r[9] else None,
                    "fact_date_source": str(r[10] or "created"),
                    "source_occurred_at": r[11].isoformat() if r[11] else None,
                    "created_at": r[7].isoformat() if r[7] else None,
                    "relation_type": str(r[8] or "extracted"),
                }
                for r in cur.fetchall()
            ]
            return {
                "layer": "l2",
                "item": item,
                "l2_threads": [],
                "l1_utterances": l1_list,
                "chat_messages": chats_list,
                "digests": digests_list,
                "l3_facts": l3_facts,
                "inferred_l2": [],
                "inferred_chats": [],
                "filter_token": f"session:{sid}",
                "counts": {
                    "l1": len(l1_list),
                    "messages": len(chats_list),
                    "digests": len(digests_list),
                    "l3": len(l3_facts),
                },
            }

    def admin_purge_time_range(
        self,
        *,
        start_ts: dt.datetime,
        end_ts: dt.datetime,
        layers: list[str],
        zone: str | None = None,
        dry_run: bool = True,
    ) -> dict[str, int]:
        """Preview (`dry_run=True`) or delete (`dry_run=False`) conversations/memory in `[start_ts, end_ts]`.

        Personal vaults (`PRIVATE:*` and `SECRET`-flagged L3 facts) are NEVER touched or counted.
        """
        if start_ts >= end_ts:
            raise ValueError("start_ts must be strictly earlier than end_ts")
        allowed = {"l1", "l2", "l3", "messages", "digests"}
        selected = [l for l in layers if l in allowed]
        if not selected:
            raise ValueError("Select at least one layer from: l1, l2, l3, messages, digests")
        z = (zone or "").strip() or None
        counts: dict[str, int] = {}

        def _exec(cur: Any, table: str, ts_col: str, extra_where: str, params: list[Any]) -> int:
            where = f"{ts_col} >= %s AND {ts_col} <= %s"
            full_params: list[Any] = [start_ts, end_ts]
            if extra_where:
                where += f" AND {extra_where}"
                full_params.extend(params)
            if dry_run:
                cur.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}", tuple(full_params))
                return int(cur.fetchone()[0])
            cur.execute(f"DELETE FROM {table} WHERE {where}", tuple(full_params))
            return int(cur.rowcount)

        with self._tx() as cur:
            if "l1" in selected:
                l1_w = "scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(flags))"
                if z:
                    l1_w = f"zone = %s AND {l1_w}"
                counts["l1"] = _exec(cur, "memory_l1", "ts", l1_w, [z] if z else [])
            if "l2" in selected:
                l2_w = "scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(flags))"
                if z:
                    l2_w = f"zone = %s AND {l2_w}"
                counts["l2"] = _exec(cur, "memory_l2", "updated_at", l2_w, [z] if z else [])
            if "l3" in selected:
                counts["l3"] = _exec(
                    cur,
                    "memory_l3",
                    "COALESCE(source_occurred_at, fact_date::timestamptz, created_at)",
                    "scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(flags))",
                    [],
                )
            if "messages" in selected:
                counts["messages"] = _exec(
                    cur,
                    "messages_archive",
                    "sent_at",
                    "scope NOT LIKE 'PRIVATE:%%'",
                    [],
                )
            if "digests" in selected:
                counts["digests"] = _exec(
                    cur,
                    "message_digests",
                    "COALESCE(source_latest_at, created_at)",
                    "scope NOT LIKE 'PRIVATE:%%'",
                    [],
                )
        counts["total"] = sum(counts.values())
        return counts

    def reclassify_memory_item(
        self,
        *,
        layer: str,
        item_id: Any,
        preset: str | None = None,
        scope: str | None = None,
        flags: Sequence[str] | None = None,
        hidden_from: Sequence[str] | None = None,
        known_to: Sequence[str] | None = None,
        cascade: bool = True,
        dry_run: bool = False,
        allow_vault_source: bool = False,
    ) -> dict[str, Any]:
        """Reclassify an L3 fact, L2 thread, L1 utterance, or KG entity/relation with full lineage cascade.

        When reclassifying an L3 fact with `cascade=True`:
          L3 fact -> linked source `memory_l2` threads (`memory_l3_sources`)
                  -> linked `memory_l1` utterances (`memory_l1.session_id`)
                  -> linked `messages_archive` rows (`messages_archive.l2_session_id`).
        """
        from .privacy import resolve_visibility_spec, visibility_label_for  # noqa: PLC0415

        lay = (layer or "").strip().lower()
        if lay not in ("l3", "l2", "l1", "kg_entity", "kg_relation"):
            raise ValueError(f"Nieobsługiwana warstwa przekwalifikowania: {layer!r}")

        spec = resolve_visibility_spec(
            preset=preset,
            scope=scope,
            flags=flags,
            hidden_from=hidden_from,
            known_to=known_to,
        )
        new_scope = str(spec["scope"])
        new_owner = spec["owner_id"]
        new_flags = list(spec["flags"])  # type: ignore[arg-type]
        new_hidden = list(spec["hidden_from"])  # type: ignore[arg-type]
        new_known = list(spec["known_to"])  # type: ignore[arg-type]

        def _check_vault_perm(cur_scope: str, cur_flags: Sequence[str] = ()) -> None:
            if not allow_vault_source and (
                str(cur_scope).startswith("PRIVATE:") or "SECRET" in (cur_flags or ())
            ):
                raise PermissionError("Modyfikacja istniejącego wpisu w sejfie PRIVATE:* / SECRET wymaga trybu Debug.")

        counts = {"l3": 0, "l2": 0, "l1": 0, "messages": 0, "kg_entities": 0, "kg_relations": 0}
        affected: dict[str, Any] = {"l3": [], "l2": [], "l1": [], "messages": 0, "kg_relations": 0}

        with self._tx() as cur:
            if lay == "l3":
                fid = int(item_id)
                cur.execute(
                    "SELECT fact_id, scope, flags, owner_id, content FROM memory_l3 WHERE fact_id = %s",
                    (fid,),
                )
                row = cur.fetchone()
                if not row:
                    raise ValueError(f"Fakt L3 #{fid} nie istnieje")
                _check_vault_perm(str(row[1]), list(row[2] or []))
                eff_owner = str(new_owner or row[3] or "przemek")
                counts["l3"] = 1
                affected["l3"] = [{"id": fid, "content": str(row[4])[:140], "old_scope": str(row[1])}]

                l2_ids: list[str] = []
                if cascade:
                    l2_vault_guard = "" if allow_vault_source else " AND m.scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(m.flags))"
                    cur.execute(
                        f"""
                        SELECT DISTINCT m.session_id, m.zone, m.active_topic, m.scope
                        FROM memory_l3_sources s
                        JOIN memory_l2 m ON m.session_id = s.l2_session_id
                        WHERE s.fact_id = %s{l2_vault_guard}
                        """,
                        (fid,),
                    )
                    for r2 in cur.fetchall():
                        l2_ids.append(str(r2[0]))
                        affected["l2"].append(
                            {"session_id": str(r2[0]), "zone": str(r2[1]), "topic": str(r2[2]), "old_scope": str(r2[3])}
                        )
                    counts["l2"] = len(l2_ids)
                    if l2_ids:
                        l1_vg = "" if allow_vault_source else " AND scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(flags))"
                        cur.execute(
                            f"SELECT utterance_id, zone, speaker, text FROM memory_l1 WHERE session_id = ANY(%s){l1_vg} ORDER BY ts ASC",
                            (l2_ids,),
                        )
                        l1_rows = cur.fetchall()
                        counts["l1"] = len(l1_rows)
                        affected["l1"] = [
                            {"id": int(x[0]), "zone": str(x[1]), "speaker": str(x[2]), "text": str(x[3])[:100]}
                            for x in l1_rows[:20]
                        ]
                        cur.execute(
                            f"SELECT COUNT(*) FROM messages_archive WHERE l2_session_id = ANY(%s){l1_vg}",
                            (l2_ids,),
                        )
                        counts["messages"] = int(cur.fetchone()[0])
                        affected["messages"] = counts["messages"]

                if not dry_run:
                    cur.execute(
                        """
                        UPDATE memory_l3
                        SET scope = %s, owner_id = %s, flags = %s, hidden_from = %s, known_to = %s
                        WHERE fact_id = %s
                        """,
                        (new_scope, eff_owner, new_flags, new_hidden, new_known, fid),
                    )
                    cur.execute(
                        "UPDATE kg_entity_links SET scope = %s WHERE target_type = 'l3' AND target_id = %s",
                        (new_scope, str(fid)),
                    )
                    if cascade and l2_ids:
                        l1_vg = "" if allow_vault_source else " AND scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(flags))"
                        cur.execute(
                            f"""
                            UPDATE memory_l2
                            SET scope = %s, flags = %s, hidden_from = %s
                            WHERE session_id = ANY(%s){l1_vg}
                            """,
                            (new_scope, new_flags, new_hidden, l2_ids),
                        )
                        cur.execute(
                            "UPDATE kg_entity_links SET scope = %s WHERE target_type = 'l2' AND target_id = ANY(%s)",
                            (new_scope, l2_ids),
                        )
                        cur.execute(
                            f"""
                            UPDATE memory_l1
                            SET scope = %s, flags = %s, hidden_from = %s
                            WHERE session_id = ANY(%s){l1_vg}
                            """,
                            (new_scope, new_flags, new_hidden, l2_ids),
                        )
                        cur.execute(
                            f"""
                            UPDATE messages_archive
                            SET scope = %s, flags = %s
                            WHERE l2_session_id = ANY(%s){l1_vg}
                            """,
                            (new_scope, new_flags, l2_ids),
                        )

            elif lay == "l2":
                sid = str(item_id).strip()
                cur.execute(
                    "SELECT session_id, zone, active_topic, scope, flags FROM memory_l2 WHERE session_id = %s",
                    (sid,),
                )
                row = cur.fetchone()
                if not row:
                    raise ValueError(f"Wątek L2 {sid!r} nie istnieje")
                _check_vault_perm(str(row[3]), list(row[4] or []))
                counts["l2"] = 1
                affected["l2"] = [{"session_id": sid, "zone": str(row[1]), "topic": str(row[2]), "old_scope": str(row[3])}]

                l3_ids: list[int] = []
                l_vg = "" if allow_vault_source else " AND scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(flags))"
                f_vg = "" if allow_vault_source else " AND f.scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(f.flags))"
                if cascade:
                    cur.execute(f"SELECT utterance_id, zone, speaker, text FROM memory_l1 WHERE session_id = %s{l_vg} ORDER BY ts ASC", (sid,))
                    l1_rows = cur.fetchall()
                    counts["l1"] = len(l1_rows)
                    affected["l1"] = [
                        {"id": int(x[0]), "zone": str(x[1]), "speaker": str(x[2]), "text": str(x[3])[:100]}
                        for x in l1_rows[:20]
                    ]
                    cur.execute(f"SELECT COUNT(*) FROM messages_archive WHERE l2_session_id = %s{l_vg}", (sid,))
                    counts["messages"] = int(cur.fetchone()[0])
                    affected["messages"] = counts["messages"]

                    cur.execute(
                        f"""
                        SELECT DISTINCT f.fact_id, f.content, f.scope
                        FROM memory_l3_sources s
                        JOIN memory_l3 f ON f.fact_id = s.fact_id
                        WHERE s.l2_session_id = %s{f_vg}
                        """,
                        (sid,),
                    )
                    for r3 in cur.fetchall():
                        l3_ids.append(int(r3[0]))
                        affected["l3"].append({"id": int(r3[0]), "content": str(r3[1])[:140], "old_scope": str(r3[2])})
                    counts["l3"] = len(l3_ids)

                if not dry_run:
                    cur.execute(
                        "UPDATE memory_l2 SET scope = %s, flags = %s, hidden_from = %s WHERE session_id = %s",
                        (new_scope, new_flags, new_hidden, sid),
                    )
                    if cascade:
                        cur.execute(
                            f"UPDATE memory_l1 SET scope = %s, flags = %s, hidden_from = %s WHERE session_id = %s{l_vg}",
                            (new_scope, new_flags, new_hidden, sid),
                        )
                        cur.execute(
                            f"UPDATE messages_archive SET scope = %s, flags = %s WHERE l2_session_id = %s{l_vg}",
                            (new_scope, new_flags, sid),
                        )
                        if l3_ids:
                            if new_owner:
                                cur.execute(
                                    """
                                    UPDATE memory_l3
                                    SET scope = %s, owner_id = %s, flags = %s, hidden_from = %s, known_to = %s
                                    WHERE fact_id = ANY(%s)
                                    """,
                                    (new_scope, str(new_owner), new_flags, new_hidden, new_known, l3_ids),
                                )
                            else:
                                cur.execute(
                                    """
                                    UPDATE memory_l3
                                    SET scope = %s, flags = %s, hidden_from = %s, known_to = %s
                                    WHERE fact_id = ANY(%s)
                                    """,
                                    (new_scope, new_flags, new_hidden, new_known, l3_ids),
                                )

            elif lay == "l1":
                uid = int(item_id)
                cur.execute(
                    "SELECT utterance_id, zone, speaker, text, session_id, scope, flags FROM memory_l1 WHERE utterance_id = %s",
                    (uid,),
                )
                row = cur.fetchone()
                if not row:
                    raise ValueError(f"Wypowiedź L1 #{uid} nie istnieje")
                _check_vault_perm(str(row[5]), list(row[6] or []))
                sid = str(row[4]) if row[4] else None
                counts["l1"] = 1
                affected["l1"] = [{"id": uid, "zone": str(row[1]), "speaker": str(row[2]), "text": str(row[3])[:100]}]

                l3_ids = []
                if cascade and sid:
                    cur.execute("SELECT zone, active_topic, scope FROM memory_l2 WHERE session_id = %s", (sid,))
                    r2 = cur.fetchone()
                    if r2:
                        counts["l2"] = 1
                        affected["l2"] = [{"session_id": sid, "zone": str(r2[0]), "topic": str(r2[1]), "old_scope": str(r2[2])}]
                    cur.execute(
                        """
                        SELECT DISTINCT f.fact_id, f.content, f.scope
                        FROM memory_l3_sources s
                        JOIN memory_l3 f ON f.fact_id = s.fact_id
                        WHERE s.l2_session_id = %s
                        """,
                        (sid,),
                    )
                    for r3 in cur.fetchall():
                        l3_ids.append(int(r3[0]))
                        affected["l3"].append({"id": int(r3[0]), "content": str(r3[1])[:140], "old_scope": str(r3[2])})
                    counts["l3"] = len(l3_ids)

                if not dry_run:
                    cur.execute(
                        "UPDATE memory_l1 SET scope = %s, flags = %s, hidden_from = %s WHERE utterance_id = %s",
                        (new_scope, new_flags, new_hidden, uid),
                    )
                    if cascade and sid:
                        cur.execute(
                            "UPDATE memory_l2 SET scope = %s, flags = %s, hidden_from = %s WHERE session_id = %s",
                            (new_scope, new_flags, new_hidden, sid),
                        )
                        if l3_ids:
                            if new_owner:
                                cur.execute(
                                    """
                                    UPDATE memory_l3
                                    SET scope = %s, owner_id = %s, flags = %s, hidden_from = %s, known_to = %s
                                    WHERE fact_id = ANY(%s)
                                    """,
                                    (new_scope, str(new_owner), new_flags, new_hidden, new_known, l3_ids),
                                )
                            else:
                                cur.execute(
                                    """
                                    UPDATE memory_l3
                                    SET scope = %s, flags = %s, hidden_from = %s, known_to = %s
                                    WHERE fact_id = ANY(%s)
                                    """,
                                    (new_scope, new_flags, new_hidden, new_known, l3_ids),
                                )

            elif lay == "kg_entity":
                eid = int(item_id)
                cur.execute("SELECT entity_id, name, scope FROM kg_entities WHERE entity_id = %s", (eid,))
                row = cur.fetchone()
                if not row:
                    raise ValueError(f"Encja KG #{eid} nie istnieje")
                _check_vault_perm(str(row[2]))
                ename = str(row[1])
                counts["kg_entities"] = 1
                kg_vg = "" if allow_vault_source else " AND scope NOT LIKE 'PRIVATE:%%'"
                if cascade:
                    cur.execute(
                        f"SELECT COUNT(*) FROM kg_relations WHERE (subject_name = %s OR object_name = %s){kg_vg}",
                        (ename, ename),
                    )
                    counts["kg_relations"] = int(cur.fetchone()[0])
                    affected["kg_relations"] = counts["kg_relations"]
                if not dry_run:
                    cur.execute(
                        "UPDATE kg_entities SET scope = %s, updated_at = NOW() WHERE entity_id = %s",
                        (new_scope, eid),
                    )
                    if cascade:
                        cur.execute(
                            f"UPDATE kg_relations SET scope = %s WHERE (subject_name = %s OR object_name = %s){kg_vg}",
                            (new_scope, ename, ename),
                        )

            else:  # kg_relation
                rid = int(item_id)
                cur.execute("SELECT relation_id, scope FROM kg_relations WHERE relation_id = %s", (rid,))
                row = cur.fetchone()
                if not row:
                    raise ValueError(f"Relacja KG #{rid} nie istnieje")
                _check_vault_perm(str(row[1]))
                counts["kg_relations"] = 1
                affected["kg_relations"] = 1
                if not dry_run:
                    cur.execute("UPDATE kg_relations SET scope = %s WHERE relation_id = %s", (new_scope, rid))

        return {
            "dry_run": bool(dry_run),
            "layer": lay,
            "item_id": item_id,
            "cascade": bool(cascade),
            "target": {
                **spec,
                "label": visibility_label_for(new_scope, new_flags),
            },
            "counts": counts,
            "total": sum(counts.values()),
            "affected": affected,
        }

    # --- Admin Knowledge Graph CRUD (strictly excludes PRIVATE:* scope!) ---

    _KG_VALID_KINDS = frozenset({"person", "place", "event", "object", "organization", "topic"})

    def admin_kg_list(
        self,
        *,
        query: str = "",
        kind: str = "",
        limit: int = 200,
        include_vaults: bool = False,
    ) -> dict[str, Any]:
        """List KG entities and relations for Admin Console browsing & editing (excludes PRIVATE:* unless debug include_vaults)."""
        lim = max(1, min(int(limit), 500))
        q = (query or "").strip()
        k = (kind or "").strip().lower()
        with self._tx() as cur:
            e_clauses = ["TRUE"] if include_vaults else ["scope NOT LIKE 'PRIVATE:%%'"]
            e_params: list[Any] = []
            k_vals = [x.strip().lower() for x in k.split(",") if x.strip() and x.strip().lower() != "all"]
            if k_vals:
                e_clauses.append("LOWER(kind) = ANY(%s)")
                e_params.append(k_vals)
            if q:
                e_clauses.append(
                    "(name ILIKE %s OR kind ILIKE %s OR EXISTS (SELECT 1 FROM unnest(aliases) a WHERE a ILIKE %s))"
                )
                e_params.extend([f"%{q}%", f"%{q}%", f"%{q}%"])
            e_params.append(lim)
            cur.execute(
                f"""
                SELECT entity_id, kind, name, aliases, scope, created_at, updated_at
                FROM kg_entities
                WHERE {' AND '.join(e_clauses)}
                ORDER BY updated_at DESC, entity_id DESC
                LIMIT %s
                """,
                tuple(e_params),
            )
            entities = [
                {
                    "entity_id": int(r[0]),
                    "kind": r[1],
                    "name": r[2],
                    "aliases": list(r[3] or []),
                    "scope": r[4],
                    "created_at": r[5].isoformat() if r[5] else None,
                    "updated_at": r[6].isoformat() if r[6] else None,
                }
                for r in cur.fetchall()
            ]

            r_clauses = ["TRUE"] if include_vaults else ["scope NOT LIKE 'PRIVATE:%%'"]
            r_params: list[Any] = []
            if q:
                r_clauses.append("(subject_name ILIKE %s OR predicate ILIKE %s OR object_name ILIKE %s)")
                r_params.extend([f"%{q}%", f"%{q}%", f"%{q}%"])
            r_params.append(lim)
            cur.execute(
                f"""
                SELECT relation_id, subject_name, predicate, object_name, scope, created_by, confirmed, created_at
                FROM kg_relations
                WHERE {' AND '.join(r_clauses)}
                ORDER BY created_at DESC, relation_id DESC
                LIMIT %s
                """,
                tuple(r_params),
            )
            relations = [
                {
                    "relation_id": int(r[0]),
                    "subject_name": r[1],
                    "predicate": r[2],
                    "object_name": r[3],
                    "scope": r[4],
                    "created_by": r[5],
                    "confirmed": bool(r[6]),
                    "created_at": r[7].isoformat() if r[7] else None,
                }
                for r in cur.fetchall()
            ]
        return {"entities": entities, "relations": relations, "vaults_excluded": not include_vaults}

    def admin_kg_node_context(
        self,
        *,
        name: str,
        include_vaults: bool = False,
        limit: int = 12,
    ) -> dict[str, Any]:
        """Return L3 facts & L2 threads mentioning a KG entity (and its aliases) for Knowledge Base cross-linking."""
        nm = (name or "").strip()
        if not nm:
            return {"name": "", "aliases": [], "l3_facts": [], "l2_threads": [], "vaults_excluded": not include_vaults}
        lim = max(1, min(int(limit), 40))

        with self._tx() as cur:
            e_guard = "" if include_vaults else " AND scope NOT LIKE 'PRIVATE:%%'"
            cur.execute(
                f"SELECT entity_id, kind, name, aliases, scope FROM kg_entities WHERE lower(name) = lower(%s){e_guard} LIMIT 1",
                (nm,),
            )
            erow = cur.fetchone()
            aliases = list(erow[3] or []) if erow else []
            terms = [nm] + [a for a in aliases if len(str(a).strip()) >= 3]
            terms = list(dict.fromkeys(t.strip() for t in terms if t.strip()))[:6]

            # Build OR ILIKE conditions safely using parameterized array
            like_patterns = [f"%{t}%" for t in terms]
            l3_guard = "" if include_vaults else " AND f.scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(f.flags))"
            cur.execute(
                f"""
                SELECT f.fact_id, f.scope, f.category, f.content, f.source, f.confidence, f.confirmed,
                       f.flags, f.hidden_from, f.known_to, f.created_at
                FROM memory_l3 f
                WHERE (f.content ILIKE ANY(%s) OR f.source ILIKE ANY(%s)){l3_guard}
                ORDER BY f.confirmed DESC, f.created_at DESC
                LIMIT %s
                """,
                (like_patterns, like_patterns, lim),
            )
            l3_facts = [
                {
                    "id": int(r[0]),
                    "scope": str(r[1] or "HOUSEHOLD"),
                    "category": str(r[2] or "general"),
                    "content": str(r[3] or ""),
                    "source": str(r[4] or ""),
                    "confidence": float(r[5]) if r[5] is not None else 1.0,
                    "confirmed": bool(r[6]),
                    "flags": list(r[7] or []),
                    "hidden_from": list(r[8] or []),
                    "known_to": list(r[9] or []),
                    "ts": r[10].isoformat() if r[10] else None,
                }
                for r in cur.fetchall()
            ]

            l2_guard = "" if include_vaults else " AND m.scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(m.flags))"
            cur.execute(
                f"""
                SELECT m.session_id, m.zone, m.scope, m.active_topic, m.updated_at, m.flags
                FROM memory_l2 m
                WHERE (m.active_topic ILIKE ANY(%s) OR m.rolling_summary ILIKE ANY(%s)){l2_guard}
                ORDER BY m.updated_at DESC
                LIMIT 8
                """,
                (like_patterns, like_patterns),
            )
            l2_threads = [
                {
                    "session_id": str(r[0]),
                    "zone": str(r[1]),
                    "scope": str(r[2] or "HOUSEHOLD"),
                    "topic": str(r[3] or ""),
                    "updated_at": r[4].isoformat() if r[4] else None,
                    "flags": list(r[5] or []),
                }
                for r in cur.fetchall()
            ]
        return {
            "name": nm,
            "aliases": aliases,
            "l3_facts": l3_facts,
            "l2_threads": l2_threads,
            "vaults_excluded": not include_vaults,
        }

    def admin_kg_merge_entities(
        self,
        *,
        source_entity_id: int,
        target_entity_id: int,
        allow_vaults: bool = False,
    ) -> dict[str, Any]:
        """Merge duplicate KG entity `source_entity_id` into `target_entity_id`, combining aliases & repointing relations."""
        sid = int(source_entity_id)
        tid = int(target_entity_id)
        if sid == tid:
            raise ValueError("Wybierz dwie różne encje do scalenia")

        with self._tx() as cur:
            cur.execute(
                "SELECT entity_id, kind, name, aliases, scope FROM kg_entities WHERE entity_id IN (%s, %s)",
                (sid, tid),
            )
            rows = {int(r[0]): r for r in cur.fetchall()}
            if sid not in rows or tid not in rows:
                raise ValueError("Nie znaleziono jednej z encji do scalenia")
            src = rows[sid]
            dst = rows[tid]
            src_name, src_aliases, src_scope = str(src[2]), list(src[3] or []), str(src[4] or "HOUSEHOLD")
            dst_name, dst_aliases, dst_scope = str(dst[2]), list(dst[3] or []), str(dst[4] or "HOUSEHOLD")
            if not allow_vaults and (src_scope.startswith("PRIVATE:") or dst_scope.startswith("PRIVATE:")):
                raise PermissionError("Scalanie encji z prywatnego sejfu PRIVATE:* wymaga trybu Debug.")

            merged_aliases = sorted(
                {a.strip() for a in (dst_aliases + src_aliases + [src_name]) if a and a.strip() and a.strip() != dst_name}
            )
            rel_guard = "" if allow_vaults else " AND scope NOT LIKE 'PRIVATE:%%'"

            # 1. Remove relations that would become self-loops after merge
            cur.execute(
                f"""
                DELETE FROM kg_relations
                WHERE ((subject_name = %s AND object_name = %s) OR (subject_name = %s AND object_name = %s)){rel_guard}
                """,
                (src_name, dst_name, dst_name, src_name),
            )
            loops_removed = int(cur.rowcount)

            # 2. Remove relations that would collide with an existing relation on dst_name
            cur.execute(
                f"""
                DELETE FROM kg_relations r
                WHERE (r.subject_name = %s OR r.object_name = %s){rel_guard}
                  AND EXISTS (
                      SELECT 1 FROM kg_relations dup
                      WHERE dup.relation_id <> r.relation_id
                        AND dup.subject_name = CASE WHEN r.subject_name = %s THEN %s ELSE r.subject_name END
                        AND dup.predicate = r.predicate
                        AND dup.object_name = CASE WHEN r.object_name = %s THEN %s ELSE r.object_name END
                  )
                """,
                (src_name, src_name, src_name, dst_name, src_name, dst_name),
            )
            dups_removed = int(cur.rowcount)

            # 3. Repoint remaining relations from src_name -> dst_name
            cur.execute(
                f"""
                UPDATE kg_relations
                SET subject_name = CASE WHEN subject_name = %s THEN %s ELSE subject_name END,
                    object_name = CASE WHEN object_name = %s THEN %s ELSE object_name END
                WHERE (subject_name = %s OR object_name = %s){rel_guard}
                """,
                (src_name, dst_name, src_name, dst_name, src_name, src_name),
            )
            rels_updated = int(cur.rowcount)

            # 4. Update destination aliases and delete source entity
            cur.execute(
                "UPDATE kg_entities SET aliases = %s, updated_at = NOW() WHERE entity_id = %s",
                (merged_aliases, tid),
            )
            cur.execute("DELETE FROM kg_entities WHERE entity_id = %s", (sid,))

        return {
            "merged_into_id": tid,
            "merged_into_name": dst_name,
            "removed_entity_id": sid,
            "removed_entity_name": src_name,
            "aliases": merged_aliases,
            "relations_updated": rels_updated,
            "duplicates_removed": dups_removed + loops_removed,
        }

    def admin_ignore_kg_duplicate(
        self,
        *,
        entity_a_id: int,
        entity_b_id: int,
        reason: str = "",
        allow_vaults: bool = False,
    ) -> dict[str, Any]:
        """Persist a dismissed KG duplicate suggestion so it is never suggested again."""
        a = int(entity_a_id)
        b = int(entity_b_id)
        if a <= 0 or b <= 0 or a == b:
            raise ValueError("Podaj dwa różne identyfikatory encji KG")
        lo, hi = (a, b) if a < b else (b, a)
        self.ensure_kg_links_schema()
        with self._tx() as cur:
            cur.execute(
                "SELECT entity_id, name, scope FROM kg_entities WHERE entity_id IN (%s, %s)",
                (lo, hi),
            )
            rows = {int(r[0]): r for r in cur.fetchall()}
            if lo not in rows or hi not in rows:
                raise ValueError("Nie znaleziono jednej z encji KG")
            scope_a = str(rows[lo][2] or "HOUSEHOLD")
            scope_b = str(rows[hi][2] or "HOUSEHOLD")
            if not allow_vaults and (scope_a.startswith("PRIVATE:") or scope_b.startswith("PRIVATE:")):
                raise PermissionError("Ignorowanie par encji z prywatnego sejfu PRIVATE:* wymaga trybu Debug.")
            cur.execute(
                """
                INSERT INTO kg_duplicate_ignores (entity_a_id, entity_b_id, reason)
                VALUES (%s, %s, %s)
                ON CONFLICT (entity_a_id, entity_b_id) DO UPDATE SET
                    reason = EXCLUDED.reason,
                    created_at = NOW()
                """,
                (lo, hi, str(reason or "")[:160]),
            )
        return {
            "ok": True,
            "entity_a_id": lo,
            "entity_b_id": hi,
            "name_a": str(rows[lo][1]),
            "name_b": str(rows[hi][1]),
        }

    def admin_unignore_kg_duplicate(
        self,
        *,
        entity_a_id: int,
        entity_b_id: int,
    ) -> dict[str, Any]:
        """Remove a pair from `kg_duplicate_ignores` so it can be re-evaluated."""
        a = int(entity_a_id)
        b = int(entity_b_id)
        if a <= 0 or b <= 0 or a == b:
            raise ValueError("Podaj dwa różne identyfikatory encji KG")
        lo, hi = (a, b) if a < b else (b, a)
        self.ensure_kg_links_schema()
        with self._tx() as cur:
            cur.execute(
                "DELETE FROM kg_duplicate_ignores WHERE entity_a_id = %s AND entity_b_id = %s",
                (lo, hi),
            )
            removed = int(cur.rowcount)
        return {"ok": True, "removed": removed, "entity_a_id": lo, "entity_b_id": hi}

    def admin_list_ignored_kg_duplicates(self, *, include_vaults: bool = False) -> list[dict[str, Any]]:
        """List persisted ignored KG duplicate pairs (vault-filtered unless `include_vaults=True`)."""
        self.ensure_kg_links_schema()
        scope_cond = "" if include_vaults else "WHERE ea.scope NOT LIKE 'PRIVATE:%%' AND eb.scope NOT LIKE 'PRIVATE:%%'"
        with self._tx() as cur:
            cur.execute(
                f"""
                SELECT i.entity_a_id, i.entity_b_id, i.reason, i.created_at,
                       ea.kind, ea.name, ea.scope, eb.name, eb.scope
                FROM kg_duplicate_ignores i
                JOIN kg_entities ea ON ea.entity_id = i.entity_a_id
                JOIN kg_entities eb ON eb.entity_id = i.entity_b_id
                {scope_cond}
                ORDER BY i.created_at DESC
                LIMIT 100
                """
            )
            out: list[dict[str, Any]] = []
            for r in cur.fetchall():
                out.append(
                    {
                        "entity_a_id": int(r[0]),
                        "entity_b_id": int(r[1]),
                        "reason": str(r[2] or ""),
                        "created_at": r[3].isoformat() if r[3] else None,
                        "kind": str(r[4] or ""),
                        "name_a": str(r[5] or ""),
                        "scope_a": str(r[6] or "HOUSEHOLD"),
                        "name_b": str(r[7] or ""),
                        "scope_b": str(r[8] or "HOUSEHOLD"),
                    }
                )
            return out

    def admin_kg_create_entity(
        self,
        *,
        kind: str,
        name: str,
        aliases: list[str] | None = None,
    ) -> dict[str, Any]:
        k = (kind or "").strip().lower()
        n = (name or "").strip()
        if k not in self._KG_VALID_KINDS:
            raise ValueError(f"Dozwolone typy encji KG: {', '.join(sorted(self._KG_VALID_KINDS))}")
        if not n:
            raise ValueError("Nazwa encji KG nie może być pusta")
        clean_aliases = sorted({a.strip() for a in (aliases or []) if a and a.strip() and a.strip() != n})
        with self._tx() as cur:
            cur.execute(
                """
                INSERT INTO kg_entities (kind, name, aliases, scope)
                VALUES (%s, %s, %s, 'HOUSEHOLD')
                ON CONFLICT (kind, name) DO UPDATE SET
                    aliases = EXCLUDED.aliases,
                    updated_at = NOW()
                WHERE kg_entities.scope NOT LIKE 'PRIVATE:%%'
                RETURNING entity_id, kind, name, aliases, scope, created_at, updated_at
                """,
                (k, n, clean_aliases),
            )
            row = cur.fetchone()
            if not row:
                raise PermissionError("Nie można zmodyfikować encji z prywatnego zakresu.")
            return {
                "entity_id": int(row[0]),
                "kind": row[1],
                "name": row[2],
                "aliases": list(row[3] or []),
                "scope": row[4],
                "created_at": row[5].isoformat() if row[5] else None,
                "updated_at": row[6].isoformat() if row[6] else None,
            }

    def admin_kg_update_entity(
        self,
        entity_id: int,
        *,
        kind: str,
        name: str,
        aliases: list[str] | None = None,
        rename_relations: bool = True,
    ) -> dict[str, Any]:
        k = (kind or "").strip().lower()
        n = (name or "").strip()
        if k not in self._KG_VALID_KINDS:
            raise ValueError(f"Dozwolone typy encji KG: {', '.join(sorted(self._KG_VALID_KINDS))}")
        if not n:
            raise ValueError("Nazwa encji KG nie może być pusta")
        clean_aliases = sorted({a.strip() for a in (aliases or []) if a and a.strip() and a.strip() != n})
        with self._tx() as cur:
            cur.execute(
                "SELECT name, scope FROM kg_entities WHERE entity_id = %s",
                (int(entity_id),),
            )
            existing = cur.fetchone()
            if not existing:
                raise ValueError(f"Encja KG #{entity_id} nie istnieje")
            old_name, scope = str(existing[0]), str(existing[1])
            if scope.startswith("PRIVATE:"):
                raise PermissionError("Brak dostępu do encji z zakresu PRIVATE:*")

            cur.execute(
                "SELECT entity_id FROM kg_entities WHERE kind = %s AND name = %s AND entity_id <> %s",
                (k, n, int(entity_id)),
            )
            if cur.fetchone():
                raise ValueError(f"Encja ({k}, {n!r}) już istnieje — usuń duplikat zamiast nadpisywać")

            cur.execute(
                """
                UPDATE kg_entities
                SET kind = %s, name = %s, aliases = %s, updated_at = NOW()
                WHERE entity_id = %s AND scope NOT LIKE 'PRIVATE:%%'
                RETURNING entity_id, kind, name, aliases, scope, created_at, updated_at
                """,
                (k, n, clean_aliases, int(entity_id)),
            )
            row = cur.fetchone()
            relations_updated = 0
            if rename_relations and old_name != n:
                # Deduplicate any non-private relations that would collide after rename
                cur.execute(
                    """
                    DELETE FROM kg_relations r
                    WHERE r.scope NOT LIKE 'PRIVATE:%%'
                      AND (r.subject_name = %s OR r.object_name = %s)
                      AND EXISTS (
                          SELECT 1 FROM kg_relations dup
                          WHERE dup.relation_id <> r.relation_id
                            AND dup.subject_name = CASE WHEN r.subject_name = %s THEN %s ELSE r.subject_name END
                            AND dup.predicate = r.predicate
                            AND dup.object_name = CASE WHEN r.object_name = %s THEN %s ELSE r.object_name END
                      )
                    """,
                    (old_name, old_name, old_name, n, old_name, n),
                )
                cur.execute(
                    """
                    UPDATE kg_relations
                    SET subject_name = CASE WHEN subject_name = %s THEN %s ELSE subject_name END,
                        object_name = CASE WHEN object_name = %s THEN %s ELSE object_name END
                    WHERE scope NOT LIKE 'PRIVATE:%%' AND (subject_name = %s OR object_name = %s)
                    """,
                    (old_name, n, old_name, n, old_name, old_name),
                )
                relations_updated = int(cur.rowcount)
            return {
                "entity_id": int(row[0]),
                "kind": row[1],
                "name": row[2],
                "aliases": list(row[3] or []),
                "scope": row[4],
                "created_at": row[5].isoformat() if row[5] else None,
                "updated_at": row[6].isoformat() if row[6] else None,
                "relations_updated": relations_updated,
            }

    def admin_kg_delete_entity(
        self,
        entity_id: int,
        *,
        delete_relations: bool = False,
    ) -> dict[str, Any]:
        with self._tx() as cur:
            cur.execute("SELECT name, scope FROM kg_entities WHERE entity_id = %s", (int(entity_id),))
            existing = cur.fetchone()
            if not existing:
                return {"deleted": False, "relations_deleted": 0}
            name, scope = str(existing[0]), str(existing[1])
            if scope.startswith("PRIVATE:"):
                raise PermissionError("Brak dostępu do encji z zakresu PRIVATE:*")
            cur.execute(
                "DELETE FROM kg_entities WHERE entity_id = %s AND scope NOT LIKE 'PRIVATE:%%'",
                (int(entity_id),),
            )
            deleted = cur.rowcount > 0
            rel_del = 0
            if deleted and delete_relations:
                cur.execute(
                    """
                    DELETE FROM kg_relations
                    WHERE scope NOT LIKE 'PRIVATE:%%' AND (subject_name = %s OR object_name = %s)
                    """,
                    (name, name),
                )
                rel_del = int(cur.rowcount)
        return {"deleted": deleted, "name": name, "relations_deleted": rel_del}

    def admin_kg_create_relation(
        self,
        *,
        subject_name: str,
        predicate: str,
        object_name: str,
        confirmed: bool = True,
    ) -> dict[str, Any]:
        s = (subject_name or "").strip()
        p = (predicate or "").strip()
        o = (object_name or "").strip()
        if not s or not p or not o:
            raise ValueError("Podmiot, relacja i obiekt nie mogą być puste")
        with self._tx() as cur:
            cur.execute(
                """
                INSERT INTO kg_relations (subject_name, predicate, object_name, scope, created_by, confirmed)
                VALUES (%s, %s, %s, 'HOUSEHOLD', 'admin', %s)
                ON CONFLICT (subject_name, predicate, object_name) DO UPDATE SET
                    confirmed = EXCLUDED.confirmed
                WHERE kg_relations.scope NOT LIKE 'PRIVATE:%%'
                RETURNING relation_id, subject_name, predicate, object_name, scope, created_by, confirmed, created_at
                """,
                (s, p, o, bool(confirmed)),
            )
            row = cur.fetchone()
            if not row:
                raise PermissionError("Nie można zmodyfikować relacji z prywatnego zakresu.")
            return {
                "relation_id": int(row[0]),
                "subject_name": row[1],
                "predicate": row[2],
                "object_name": row[3],
                "scope": row[4],
                "created_by": row[5],
                "confirmed": bool(row[6]),
                "created_at": row[7].isoformat() if row[7] else None,
            }

    def admin_kg_update_relation(
        self,
        relation_id: int,
        *,
        subject_name: str,
        predicate: str,
        object_name: str,
        confirmed: bool = True,
    ) -> dict[str, Any]:
        s = (subject_name or "").strip()
        p = (predicate or "").strip()
        o = (object_name or "").strip()
        if not s or not p or not o:
            raise ValueError("Podmiot, relacja i obiekt nie mogą być puste")
        with self._tx() as cur:
            cur.execute("SELECT scope FROM kg_relations WHERE relation_id = %s", (int(relation_id),))
            existing = cur.fetchone()
            if not existing:
                raise ValueError(f"Relacja KG #{relation_id} nie istnieje")
            if str(existing[0]).startswith("PRIVATE:"):
                raise PermissionError("Brak dostępu do relacji z zakresu PRIVATE:*")
            cur.execute(
                """
                SELECT relation_id FROM kg_relations
                WHERE subject_name = %s AND predicate = %s AND object_name = %s AND relation_id <> %s
                """,
                (s, p, o, int(relation_id)),
            )
            if cur.fetchone():
                raise ValueError("Taka relacja KG już istnieje")
            cur.execute(
                """
                UPDATE kg_relations
                SET subject_name = %s, predicate = %s, object_name = %s, confirmed = %s
                WHERE relation_id = %s AND scope NOT LIKE 'PRIVATE:%%'
                RETURNING relation_id, subject_name, predicate, object_name, scope, created_by, confirmed, created_at
                """,
                (s, p, o, bool(confirmed), int(relation_id)),
            )
            row = cur.fetchone()
            return {
                "relation_id": int(row[0]),
                "subject_name": row[1],
                "predicate": row[2],
                "object_name": row[3],
                "scope": row[4],
                "created_by": row[5],
                "confirmed": bool(row[6]),
                "created_at": row[7].isoformat() if row[7] else None,
            }

    def admin_kg_delete_relation(self, relation_id: int) -> bool:
        with self._tx() as cur:
            cur.execute("SELECT scope FROM kg_relations WHERE relation_id = %s", (int(relation_id),))
            existing = cur.fetchone()
            if not existing:
                return False
            if str(existing[0]).startswith("PRIVATE:"):
                raise PermissionError("Brak dostępu do relacji z zakresu PRIVATE:*")
            cur.execute(
                "DELETE FROM kg_relations WHERE relation_id = %s AND scope NOT LIKE 'PRIVATE:%%'",
                (int(relation_id),),
            )
            return cur.rowcount > 0

    def admin_wipe_all_memory(
        self,
        *,
        dry_run: bool = True,
        include_vaults: bool = False,
    ) -> dict[str, Any]:
        """Preview (`dry_run=True`) or wipe (`dry_run=False`) ALL Alfred memory, KG, chats, and dreaming state.

        Strictly preserves `persons` (household registry), `.env`, and chat app bridge logins.
        When `include_vaults=True` and `dry_run=False`, performs a BLIND wipe of private rows
        (never returning their count or content to avoid side-channel leaks).
        """
        counts: dict[str, int] = {}

        def _count_or_delete(cur: Any, table: str, where_public: str = "TRUE") -> int:
            if dry_run:
                cur.execute(f"SELECT COUNT(*) FROM {table} WHERE {where_public}")
                return int(cur.fetchone()[0])
            # Count visible (public) rows first so we never expose private row counts
            cur.execute(f"SELECT COUNT(*) FROM {table} WHERE {where_public}")
            pub_n = int(cur.fetchone()[0])
            if include_vaults:
                cur.execute(f"DELETE FROM {table}")
            else:
                cur.execute(f"DELETE FROM {table} WHERE {where_public}")
            return pub_n

        with self._tx() as cur:
            counts["l1"] = _count_or_delete(cur, "memory_l1")
            counts["l2"] = _count_or_delete(cur, "memory_l2")
            counts["l3_public"] = _count_or_delete(
                cur, "memory_l3", "scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(flags))"
            )
            counts["kg_entities"] = _count_or_delete(cur, "kg_entities", "scope NOT LIKE 'PRIVATE:%%'")
            counts["kg_relations"] = _count_or_delete(cur, "kg_relations", "scope NOT LIKE 'PRIVATE:%%'")
            counts["messages"] = _count_or_delete(cur, "messages_archive", "scope NOT LIKE 'PRIVATE:%%'")
            counts["digests"] = _count_or_delete(cur, "message_digests", "scope NOT LIKE 'PRIVATE:%%'")
            counts["router_queue"] = _count_or_delete(cur, "router_training_queue")
            counts["router_examples"] = _count_or_delete(cur, "router_training_examples")
            counts["kb_jobs"] = _count_or_delete(cur, "kb_jobs")
            counts["reminders"] = _count_or_delete(cur, "proactive_reminders", "scope NOT LIKE 'PRIVATE:%%'")
            counts["notifications"] = _count_or_delete(cur, "notifications", "scope NOT LIKE 'PRIVATE:%%'")
            counts["sentiment_threads"] = _count_or_delete(cur, "sentiment_threads", "scope NOT LIKE 'PRIVATE:%%'")
            counts["sentiment_records"] = _count_or_delete(cur, "sentiment_records", "scope NOT LIKE 'PRIVATE:%%'")
            counts["sentiment_reports"] = _count_or_delete(cur, "sentiment_reports", "scope NOT LIKE 'PRIVATE:%%'")
            if include_vaults and not dry_run:
                cur.execute("DELETE FROM vault_access_log")

        counts["total"] = sum(counts.values())
        return {
            "dry_run": dry_run,
            "counts": counts,
            "vaults_wiped": bool(include_vaults and not dry_run),
            "vaults_untouched": not bool(include_vaults),
            "persons_preserved": True,
            "chat_logins_preserved": True,
        }

    def admin_all_databases_overview(self, *, include_vaults: bool = False) -> dict[str, Any]:
        """Return safe row/size inventory across ALL Alfred PostgreSQL databases (alfred, synapse, mautrix_*)."""
        alfred_counts: dict[str, int] = {}
        alfred_size = 0
        persons_total = 0
        persons_custom = 0
        with self._tx() as cur:
            cur.execute("SELECT pg_database_size(current_database())")
            alfred_size = int(cur.fetchone()[0] or 0)

            def _cnt(table: str, where_pub: str = "TRUE") -> int:
                w = "TRUE" if include_vaults else where_pub
                cur.execute(f"SELECT COUNT(*) FROM {table} WHERE {w}")
                return int(cur.fetchone()[0] or 0)

            alfred_counts["memory_l1"] = _cnt("memory_l1", "scope NOT LIKE 'PRIVATE:%%'")
            alfred_counts["memory_l2"] = _cnt("memory_l2", "scope NOT LIKE 'PRIVATE:%%'")
            alfred_counts["memory_l3"] = _cnt(
                "memory_l3", "scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(flags))"
            )
            alfred_counts["memory_l3_sources"] = _cnt("memory_l3_sources") if include_vaults else 0
            if not include_vaults:
                cur.execute(
                    """
                    SELECT COUNT(*) FROM memory_l3_sources s
                    JOIN memory_l3 f ON f.fact_id = s.fact_id
                    WHERE f.scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(f.flags))
                    """
                )
                alfred_counts["memory_l3_sources"] = int(cur.fetchone()[0] or 0)
            alfred_counts["kg_entities"] = _cnt("kg_entities", "scope NOT LIKE 'PRIVATE:%%'")
            alfred_counts["kg_relations"] = _cnt("kg_relations", "scope NOT LIKE 'PRIVATE:%%'")
            alfred_counts["messages_archive"] = _cnt("messages_archive", "scope NOT LIKE 'PRIVATE:%%'")
            alfred_counts["message_digests"] = _cnt("message_digests", "scope NOT LIKE 'PRIVATE:%%'")
            alfred_counts["chat_scope_overrides"] = _cnt("chat_scope_overrides", "scope NOT LIKE 'PRIVATE:%%'")
            alfred_counts["proactive_reminders"] = _cnt("proactive_reminders", "scope NOT LIKE 'PRIVATE:%%'")
            alfred_counts["notifications"] = _cnt("notifications", "scope NOT LIKE 'PRIVATE:%%'")
            alfred_counts["router_training_queue"] = _cnt("router_training_queue")
            alfred_counts["router_training_examples"] = _cnt("router_training_examples")
            alfred_counts["kb_jobs"] = _cnt("kb_jobs")
            alfred_counts["actions_log"] = _cnt("actions_log")
            alfred_counts["egress_log"] = _cnt("egress_log")
            alfred_counts["bridge_health"] = _cnt("bridge_health")
            if include_vaults:
                alfred_counts["vault_access_log"] = _cnt("vault_access_log")
            cur.execute("SELECT COUNT(*), COUNT(*) FILTER (WHERE person_id NOT IN ('przemek', 'marta', 'romek')) FROM persons")
            pr = cur.fetchone()
            persons_total, persons_custom = int(pr[0] or 0), int(pr[1] or 0)

        def _inspect_sibling(dbname: str, queries: dict[str, str]) -> dict[str, Any]:
            info: dict[str, Any] = {"available": False, "tables": 0, "size_bytes": 0, "counts": {}}
            conn = None
            try:
                conn = self._connect_sibling_db(dbname)
                with conn.cursor() as cur:
                    cur.execute("SELECT pg_database_size(current_database())")
                    info["size_bytes"] = int(cur.fetchone()[0] or 0)
                    cur.execute("SELECT COUNT(*) FROM pg_tables WHERE schemaname = 'public'")
                    info["tables"] = int(cur.fetchone()[0] or 0)
                    for k, sql in queries.items():
                        try:
                            cur.execute(sql)
                            info["counts"][k] = int(cur.fetchone()[0] or 0)
                        except Exception:
                            conn.rollback()
                            info["counts"][k] = 0
                info["available"] = True
            except Exception as exc:
                info["error"] = str(exc)
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
            return info

        synapse_info = _inspect_sibling(
            "synapse",
            {
                "rooms": "SELECT COUNT(*) FROM rooms",
                "events": "SELECT COUNT(*) FROM events",
                "media": "SELECT COUNT(*) FROM local_media_repository",
                "users": "SELECT COUNT(*) FROM users",
            },
        )
        wa_info = _inspect_sibling(
            "mautrix_whatsapp",
            {
                "portals": "SELECT COUNT(*) FROM portal",
                "messages": "SELECT COUNT(*) FROM message",
                "ghosts": "SELECT COUNT(*) FROM ghost",
                "logins": "SELECT COUNT(*) FROM user_login",
            },
        )
        meta_info = _inspect_sibling(
            "mautrix_meta",
            {
                "portals": "SELECT COUNT(*) FROM portal",
                "messages": "SELECT COUNT(*) FROM message",
                "ghosts": "SELECT COUNT(*) FROM ghost",
                "logins": "SELECT COUNT(*) FROM user_login",
            },
        )

        return {
            "alfred": {
                "available": True,
                "size_bytes": alfred_size,
                "counts": alfred_counts,
                "total_rows": sum(alfred_counts.values()),
                "persons_total": persons_total,
                "persons_custom": persons_custom,
                "vaults_visible": bool(include_vaults),
            },
            "synapse": synapse_info,
            "mautrix_whatsapp": wa_info,
            "mautrix_meta": meta_info,
        }

    def admin_wipe_alfred_database_complete(self, *, reset_persons: bool = False) -> dict[str, Any]:
        """Truncate EVERY data, memory, KG, chat, proactive, override, and audit table in `alfred` DB (incl. vaults).

        When `reset_persons=True`, also wipes custom contacts and restores the 3 canonical default resident profiles
        (`przemek`, `marta`, `romek`) so core Alfred policies & prompts remain operational.
        """
        tables = [
            "memory_l3_sources",
            "memory_l3",
            "memory_l2",
            "memory_l1",
            "kg_entities",
            "kg_relations",
            "messages_archive",
            "message_digests",
            "chat_scope_overrides",
            "ignored_chats",
            "proactive_reminders",
            "notifications",
            "sentiment_threads",
            "sentiment_records",
            "sentiment_reports",
            "sentiment_training_examples",
            "product_category_examples",
            "router_training_queue",
            "router_training_examples",
            "kb_jobs",
            "actions_log",
            "egress_log",
            "vault_access_log",
            "bridge_health",
        ]
        with self._tx() as cur:
            cur.execute(f"TRUNCATE TABLE {', '.join(tables)} RESTART IDENTITY CASCADE")
            if reset_persons:
                cur.execute("TRUNCATE TABLE persons CASCADE")
                cur.execute(
                    """
                    INSERT INTO persons (
                        person_id, display_name, voice_access, relation, grammatical_gender,
                        name_forms, address_form, greet_by_name, notify_service,
                        phone_number, phone_numbers, signal_id
                    ) VALUES
                        ('przemek', 'Przemek', 'full', 'domownik', 'm',
                         '{"D":"Przemka","C":"Przemkowi","B":"Przemka","N":"Przemkiem","Ms":"Przemku","W":"Przemku"}'::jsonb,
                         'ty', TRUE, 'signal:przemek', '+48665763670', ARRAY['+48665763670'], '+48665763670'),
                        ('marta', 'Marta', 'full', 'domownik', 'f',
                         '{"D":"Marty","C":"Marcie","B":"Martę","N":"Martą","Ms":"Marcie","W":"Marto"}'::jsonb,
                         'ty', TRUE, 'signal:marta', '+48517459221', ARRAY['+48517459221'], '+48517459221'),
                        ('romek', 'Romek', 'none', 'syn', 'm',
                         '{"D":"Romka","C":"Romkowi","B":"Romka","N":"Romkiem","Ms":"Romku","W":"Romku"}'::jsonb,
                         'ty', TRUE, NULL, NULL, '{}', NULL)
                    ON CONFLICT (person_id) DO NOTHING
                    """
                )
        self._bridge_ident_cache.clear()
        return {
            "database": "alfred",
            "tables_truncated": tables,
            "tables_count": len(tables),
            "vaults_wiped": True,
            "persons_reset_to_defaults": bool(reset_persons),
        }

    def admin_reset_sibling_database(self, dbname: str) -> dict[str, Any]:
        """Completely wipe all tables & data in a whitelisted bridge database (`synapse`, `mautrix_whatsapp`, `mautrix_meta`).

        Uses `DROP SCHEMA public CASCADE; CREATE SCHEMA public;` after terminating active backends so the
        database's exact encoding & collation (notably `LC_COLLATE='C'` required by Synapse) are preserved and
        each service automatically re-creates its clean schema on restart.
        """
        allowed = {"synapse", "mautrix_whatsapp", "mautrix_meta"}
        target = (dbname or "").strip()
        if target not in allowed:
            raise PermissionError(f"Reset bazy {dbname!r} jest niedozwolony (dozwolone: {sorted(allowed)})")

        # Terminate active connections to target database first (from alfred DB connection)
        terminated = 0
        with self._tx() as cur:
            cur.execute(
                """
                SELECT COUNT(pg_terminate_backend(pid))
                FROM pg_stat_activity
                WHERE datname = %s AND pid <> pg_backend_pid()
                """,
                (target,),
            )
            terminated = int(cur.fetchone()[0] or 0)

        conn = None
        tables_before = 0
        try:
            conn = self._connect_sibling_db(target)
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM pg_tables WHERE schemaname = 'public'")
                tables_before = int(cur.fetchone()[0] or 0)
                cur.execute("DROP SCHEMA public CASCADE")
                cur.execute("CREATE SCHEMA public")
                cur.execute("GRANT ALL ON SCHEMA public TO CURRENT_USER")
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
        self._bridge_ident_cache.clear()
        return {
            "database": target,
            "wiped": True,
            "tables_dropped": tables_before,
            "backends_terminated": terminated,
        }

    def admin_recent_audit(
        self,
        *,
        limit: int = 40,
        include_vault_log: bool = False,
    ) -> dict[str, list[dict[str, Any]]]:
        """Return recent cloud egress, HA actions, dreaming jobs, bridge health, and (in debug mode) vault_access_log."""
        lim = max(1, min(int(limit), 200))
        vault_log: list[dict[str, Any]] = []
        with self._tx() as cur:
            cur.execute(
                """
                SELECT id, ts, destination, model, purpose, bytes, tokens_in, tokens_out, blocked, block_reason
                FROM egress_log ORDER BY ts DESC LIMIT %s
                """,
                (lim,),
            )
            egress = [
                {
                    "id": int(r[0]),
                    "ts": r[1].isoformat() if r[1] else None,
                    "destination": r[2],
                    "model": r[3],
                    "purpose": r[4],
                    "bytes": int(r[5] or 0),
                    "tokens_in": int(r[6] or 0),
                    "tokens_out": int(r[7] or 0),
                    "blocked": bool(r[8]),
                    "block_reason": r[9],
                }
                for r in cur.fetchall()
            ]
            cur.execute(
                """
                SELECT id, ts, requester_person_id, channel, tool, params_redacted, result, blocked
                FROM actions_log ORDER BY ts DESC LIMIT %s
                """,
                (lim,),
            )
            actions = [
                {
                    "id": int(r[0]),
                    "ts": r[1].isoformat() if r[1] else None,
                    "requester": r[2],
                    "channel": r[3],
                    "tool": r[4],
                    "params": r[5] or {},
                    "result": r[6],
                    "blocked": bool(r[7]),
                }
                for r in cur.fetchall()
            ]
            cur.execute(
                """
                SELECT job_id, kind, started_at, finished_at, lookback_days, status, stats
                FROM kb_jobs ORDER BY started_at DESC LIMIT %s
                """,
                (lim,),
            )
            jobs = [
                {
                    "job_id": int(r[0]),
                    "kind": r[1],
                    "started_at": r[2].isoformat() if r[2] else None,
                    "finished_at": r[3].isoformat() if r[3] else None,
                    "lookback_days": int(r[4] or 0),
                    "status": r[5],
                    "stats": r[6] or {},
                }
                for r in cur.fetchall()
            ]
            if include_vault_log:
                cur.execute(
                    """
                    SELECT id, ts, owner_id, record_type, record_id, accessor, purpose, channel
                    FROM vault_access_log ORDER BY ts DESC LIMIT %s
                    """,
                    (lim,),
                )
                vault_log = [
                    {
                        "id": int(r[0]),
                        "ts": r[1].isoformat() if r[1] else None,
                        "owner_id": r[2],
                        "record_type": r[3],
                        "record_id": int(r[4]) if r[4] is not None else None,
                        "accessor": r[5],
                        "purpose": r[6],
                        "channel": r[7],
                    }
                    for r in cur.fetchall()
                ]
        out: dict[str, list[dict[str, Any]]] = {
            "egress_log": egress,
            "actions_log": actions,
            "kb_jobs": jobs,
            "bridge_health": self.get_bridge_health(),
        }
        if include_vault_log:
            out["vault_access_log"] = vault_log
        return out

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
        confidence: float | None = None,
        confirmed: bool = False,
        fact_date: dt.date | str | None = None,
        fact_date_source: str | None = None,
        source_occurred_at: dt.datetime | str | None = None,
    ) -> int:
        eff_conf = float(confidence) if confidence is not None else (1.0 if confirmed else 0.85)
        parsed_manual = parse_iso_date(fact_date) if fact_date_source == "manual" else None
        parsed_llm = parse_iso_date(fact_date) if fact_date_source != "manual" else None
        resolved_date, resolved_src, norm_src_dt = resolve_l3_fact_dates(
            content=content,
            source_occurred_at=source_occurred_at,
            llm_fact_date=parsed_llm,
            manual_fact_date=parsed_manual,
        )
        eff_src = fact_date_source if fact_date_source in ("semantic", "source", "manual", "created") else resolved_src
        with self._tx() as cur:
            cur.execute(
                """
                INSERT INTO memory_l3 (
                    scope, flags, known_to, hidden_from, owner_id, category, content, source,
                    confidence, confirmed, fact_date, fact_date_source, source_occurred_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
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
                    eff_conf,
                    bool(confirmed),
                    resolved_date,
                    eff_src,
                    norm_src_dt,
                ),
            )
            return int(cur.fetchone()[0])

    # ------------------------------------------------------------------
    # Proactive Notification Broker & Reminders (DESIGN.md 3.3.M, 4.2)
    # ------------------------------------------------------------------

    def notification_exists_dedup(self, dedup_key: str, *, within_hours: int = 24) -> bool:
        """Check whether a non-failed notification with `dedup_key` was already recorded recently."""
        dk = (dedup_key or "").strip()
        if not dk:
            return False
        with self._tx() as cur:
            cur.execute(
                """
                SELECT 1
                FROM notifications
                WHERE dedup_key = %s
                  AND status IN ('sent', 'dry_run', 'suppressed')
                  AND ts >= NOW() - (%s || ' hours')::interval
                LIMIT 1
                """,
                (dk, int(max(1, within_hours))),
            )
            return cur.fetchone() is not None

    def log_notification(
        self,
        *,
        source: str,
        severity: str,
        title: str,
        message: str,
        recipient_person_id: str,
        scope: str = "HOUSEHOLD",
        flags: Sequence[str] | None = None,
        desired_channel: str = "voice",
        channel: str = "voice",
        fallback_reason: str | None = None,
        house_mode: str | None = None,
        zone: str | None = None,
        dedup_key: str | None = None,
        status: str = "sent",
        metadata: dict[str, Any] | None = None,
    ) -> int:
        sev = severity if severity in ("info", "normal", "urgent", "critical") else "normal"
        sc = scope if scope in ("HOUSEHOLD", "PRIVATE:przemek", "PRIVATE:marta") else "HOUSEHOLD"
        st = status if status in ("queued", "sent", "dry_run", "failed", "suppressed") else "sent"
        with self._tx() as cur:
            cur.execute(
                """
                INSERT INTO notifications (
                    source, severity, title, message, recipient_person_id, scope, flags,
                    desired_channel, channel, fallback_reason, house_mode, zone,
                    dedup_key, status, metadata, sent_at
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s,
                    %s, %s, %s::jsonb,
                    CASE WHEN %s IN ('sent', 'dry_run') THEN NOW() ELSE NULL END
                )
                RETURNING notification_id
                """,
                (
                    source,
                    sev,
                    title[:240],
                    message[:2000],
                    recipient_person_id or "household",
                    sc,
                    list(flags or []),
                    desired_channel,
                    channel,
                    fallback_reason,
                    house_mode,
                    zone,
                    dedup_key or None,
                    st,
                    json.dumps(metadata or {}, ensure_ascii=False),
                    st,
                ),
            )
            return int(cur.fetchone()[0])

    def list_notifications(
        self,
        *,
        limit: int = 50,
        include_vaults: bool = False,
        source: str | None = None,
    ) -> list[dict[str, Any]]:
        lim = max(1, min(int(limit), 200))
        clauses: list[str] = []
        params: list[Any] = []
        if source:
            clauses.append("source = %s")
            params.append(source)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(lim)
        with self._tx() as cur:
            cur.execute(
                f"""
                SELECT notification_id, ts, source, severity, title, message,
                       recipient_person_id, scope, flags, desired_channel, channel,
                       fallback_reason, house_mode, zone, dedup_key, status, metadata, sent_at
                FROM notifications
                {where}
                ORDER BY ts DESC
                LIMIT %s
                """,
                params,
            )
            out: list[dict[str, Any]] = []
            for r in cur.fetchall():
                sc = str(r[7] or "HOUSEHOLD")
                is_priv = sc.startswith("PRIVATE:") or "SECRET" in (r[8] or [])
                redacted = is_priv and not include_vaults
                out.append(
                    {
                        "id": int(r[0]),
                        "ts": r[1].isoformat() if r[1] else None,
                        "source": str(r[2]),
                        "severity": str(r[3]),
                        "title": "[Prywatne powiadomienie z sejfu]" if redacted else str(r[4]),
                        "message": "[Ukryte — włącz tryb Debug aby zobaczyć treść z sejfu]" if redacted else str(r[5]),
                        "recipient": str(r[6]),
                        "scope": sc,
                        "flags": list(r[8] or []),
                        "desired_channel": str(r[9]),
                        "channel": str(r[10]),
                        "fallback_reason": r[11],
                        "house_mode": r[12],
                        "zone": r[13],
                        "dedup_key": r[14],
                        "status": str(r[15]),
                        "metadata": {} if redacted else (dict(r[16]) if isinstance(r[16], dict) else {}),
                        "sent_at": r[17].isoformat() if r[17] else None,
                        "redacted": redacted,
                    }
                )
            return out

    def create_reminder(
        self,
        *,
        title: str,
        due_at: dt.datetime,
        details: str = "",
        location: str = "",
        travel_minutes: int | None = None,
        lead_minutes: int = 15,
        recipient_person_id: str = "household",
        scope: str = "HOUSEHOLD",
        flags: Sequence[str] | None = None,
        severity: str = "urgent",
        source: str = "manual",
        recurrence: str = "none",
        expires_at: dt.datetime | None = None,
    ) -> dict[str, Any]:
        ttl = (title or "").strip()
        if not ttl:
            raise ValueError("Tytuł przypomnienia nie może być pusty")
        rec = recipient_person_id if recipient_person_id in ("przemek", "marta", "household") else "household"
        sc = scope if scope in ("HOUSEHOLD", "PRIVATE:przemek", "PRIVATE:marta") else "HOUSEHOLD"
        sev = severity if severity in ("info", "normal", "urgent", "critical") else "urgent"
        recur = recurrence if recurrence in ("none", "daily", "weekly", "monthly", "yearly") else "none"
        due = due_at if due_at.tzinfo is not None else due_at.astimezone()
        eff_exp = expires_at
        if eff_exp is None and recur == "none":
            eff_exp = due + dt.timedelta(hours=6)
        with self._tx() as cur:
            cur.execute(
                """
                INSERT INTO proactive_reminders (
                    title, details, due_at, location, travel_minutes, lead_minutes,
                    recipient_person_id, scope, flags, severity, source, recurrence, expires_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING reminder_id, created_at
                """,
                (
                    ttl[:240],
                    (details or "").strip()[:1000],
                    due,
                    (location or "").strip()[:300],
                    int(travel_minutes) if travel_minutes is not None else None,
                    max(0, min(int(lead_minutes), 180)),
                    rec,
                    sc,
                    list(flags or []),
                    sev,
                    source or "manual",
                    recur,
                    eff_exp,
                ),
            )
            rid, created_at = cur.fetchone()
        return {
            "id": int(rid),
            "title": ttl[:240],
            "details": (details or "").strip()[:1000],
            "due_at": due.isoformat(),
            "location": (location or "").strip()[:300],
            "travel_minutes": int(travel_minutes) if travel_minutes is not None else None,
            "lead_minutes": max(0, min(int(lead_minutes), 180)),
            "recipient": rec,
            "scope": sc,
            "flags": list(flags or []),
            "severity": sev,
            "source": source or "manual",
            "status": "pending",
            "recurrence": recur,
            "expires_at": eff_exp.isoformat() if eff_exp else None,
            "created_at": created_at.isoformat() if created_at else None,
        }

    def list_reminders(
        self,
        *,
        include_done: bool = False,
        include_vaults: bool = False,
        limit: int = 80,
    ) -> list[dict[str, Any]]:
        lim = max(1, min(int(limit), 200))
        clauses: list[str] = []
        if not include_done:
            clauses.append("status IN ('pending', 'prep_sent', 'notified')")
        if not include_vaults:
            clauses.append("scope = 'HOUSEHOLD'")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._tx() as cur:
            cur.execute(
                f"""
                SELECT reminder_id, title, details, due_at, location, travel_minutes,
                       lead_minutes, recipient_person_id, scope, flags, severity,
                       source, status, created_at, notified_at, recurrence, expires_at, snoozed_until
                FROM proactive_reminders
                {where}
                ORDER BY
                    CASE WHEN status IN ('pending', 'prep_sent') THEN 0 ELSE 1 END,
                    due_at ASC
                LIMIT %s
                """,
                (lim,),
            )
            return [
                {
                    "id": int(r[0]),
                    "title": str(r[1]),
                    "details": str(r[2] or ""),
                    "due_at": r[3].isoformat() if r[3] else None,
                    "location": str(r[4] or ""),
                    "travel_minutes": int(r[5]) if r[5] is not None else None,
                    "lead_minutes": int(r[6] or 15),
                    "recipient": str(r[7]),
                    "scope": str(r[8]),
                    "flags": list(r[9] or []),
                    "severity": str(r[10]),
                    "source": str(r[11]),
                    "status": str(r[12]),
                    "created_at": r[13].isoformat() if r[13] else None,
                    "notified_at": r[14].isoformat() if r[14] else None,
                    "recurrence": str(r[15] or "none"),
                    "expires_at": r[16].isoformat() if r[16] else None,
                    "snoozed_until": r[17].isoformat() if r[17] else None,
                }
                for r in cur.fetchall()
            ]

    def fetch_pending_reminders(self, *, horizon_hours: int = 24) -> list[dict[str, Any]]:
        """Fetch all active reminders (including vaults — broker enforces scope/Signal rules)."""
        with self._tx() as cur:
            cur.execute(
                """
                SELECT reminder_id, title, details, due_at, location, travel_minutes,
                       lead_minutes, recipient_person_id, scope, flags, severity,
                       source, status, created_at, notified_at, recurrence, expires_at
                FROM proactive_reminders
                WHERE status IN ('pending', 'prep_sent')
                  AND (snoozed_until IS NULL OR snoozed_until <= NOW())
                  AND due_at >= NOW() - INTERVAL '30 minutes'
                  AND due_at <= NOW() + (%s || ' hours')::interval
                ORDER BY due_at ASC
                """,
                (int(max(1, horizon_hours)),),
            )
            return [
                {
                    "id": int(r[0]),
                    "title": str(r[1]),
                    "details": str(r[2] or ""),
                    "due_at": r[3],
                    "location": str(r[4] or ""),
                    "travel_minutes": int(r[5]) if r[5] is not None else None,
                    "lead_minutes": int(r[6] or 15),
                    "recipient": str(r[7]),
                    "scope": str(r[8]),
                    "flags": list(r[9] or []),
                    "severity": str(r[10]),
                    "source": str(r[11]),
                    "status": str(r[12]),
                    "created_at": r[13],
                    "notified_at": r[14],
                    "recurrence": str(r[15] or "none"),
                    "expires_at": r[16],
                }
                for r in cur.fetchall()
            ]

    def fetch_upcoming_reminders(
        self,
        *,
        horizon_hours: int = 36,
        allowed_scopes: Sequence[str] | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """Fetch active, non-expired upcoming reminders restricted to `allowed_scopes` for daily agenda turns."""
        scopes = [str(s) for s in (allowed_scopes if allowed_scopes is not None else ("HOUSEHOLD",)) if s]
        if not scopes:
            return []
        with self._tx() as cur:
            cur.execute(
                """
                SELECT reminder_id, title, details, due_at, location, travel_minutes,
                       recipient_person_id, scope, flags, severity, status, recurrence
                FROM proactive_reminders
                WHERE scope = ANY(%s)
                  AND status IN ('pending', 'prep_sent', 'notified')
                  AND (snoozed_until IS NULL OR snoozed_until <= NOW())
                  AND (expires_at IS NULL OR expires_at >= NOW())
                  AND due_at >= NOW() - INTERVAL '2 hours'
                  AND due_at <= NOW() + (%s || ' hours')::interval
                ORDER BY due_at ASC
                LIMIT %s
                """,
                (scopes, int(max(1, horizon_hours)), max(1, min(int(limit), 25))),
            )
            return [
                {
                    "id": int(r[0]),
                    "kind": "reminder",
                    "title": str(r[1]),
                    "details": str(r[2] or ""),
                    "when": (
                        r[3].astimezone().strftime("%Y-%m-%d %H:%M")
                        if getattr(r[3], "tzinfo", None)
                        else (r[3].strftime("%Y-%m-%d %H:%M") if r[3] else "")
                    ),
                    "due_at": r[3].isoformat() if r[3] else None,
                    "location": str(r[4] or ""),
                    "travel_minutes": int(r[5]) if r[5] is not None else None,
                    "recipient": str(r[6] or ""),
                    "scope": str(r[7] or "HOUSEHOLD"),
                    "flags": list(r[8] or []),
                    "severity": str(r[9] or "normal"),
                    "status": str(r[10] or "pending"),
                    "recurrence": str(r[11] or "none"),
                }
                for r in cur.fetchall()
            ]

    @staticmethod
    def _advance_recurrence_dt(base: dt.datetime, recurrence: str) -> dt.datetime:
        rec = (recurrence or "none").strip().lower()
        if rec == "daily":
            return base + dt.timedelta(days=1)
        if rec == "weekly":
            return base + dt.timedelta(days=7)
        if rec == "monthly":
            y = base.year + (1 if base.month == 12 else 0)
            m = 1 if base.month == 12 else (base.month + 1)
            day = min(base.day, 28)
            return base.replace(year=y, month=m, day=day)
        if rec == "yearly":
            day = 28 if (base.month == 2 and base.day == 29) else base.day
            return base.replace(year=base.year + 1, day=day)
        return base

    def update_reminder_status(self, reminder_id: int, status: str, *, snooze_hours: int = 0) -> bool:
        if status not in ("pending", "prep_sent", "notified", "done", "dismissed", "expired", "snooze"):
            raise ValueError(f"Nieprawidłowy status przypomnienia: {status!r}")
        with self._tx() as cur:
            if status == "snooze":
                hrs = max(1, min(int(snooze_hours or 24), 168))
                cur.execute(
                    """
                    UPDATE proactive_reminders
                    SET due_at = NOW() + (%s || ' hours')::interval,
                        expires_at = CASE WHEN recurrence = 'none' THEN NOW() + (%s || ' hours')::interval ELSE NULL END,
                        status = 'pending',
                        snoozed_until = NULL
                    WHERE reminder_id = %s
                    """,
                    (hrs, hrs + 6, int(reminder_id)),
                )
                return cur.rowcount > 0
            if status == "done":
                cur.execute("SELECT due_at, recurrence FROM proactive_reminders WHERE reminder_id = %s", (int(reminder_id),))
                row = cur.fetchone()
                if row and row[1] and row[1] != "none":
                    nxt = self._advance_recurrence_dt(row[0], str(row[1]))
                    cur.execute(
                        "UPDATE proactive_reminders SET due_at = %s, status = 'pending', notified_at = NULL WHERE reminder_id = %s",
                        (nxt, int(reminder_id)),
                    )
                    return cur.rowcount > 0
            cur.execute(
                """
                UPDATE proactive_reminders
                SET status = %s,
                    notified_at = CASE WHEN %s IN ('prep_sent', 'notified') THEN NOW() ELSE notified_at END
                WHERE reminder_id = %s
                """,
                (status, status, int(reminder_id)),
            )
            return cur.rowcount > 0

    def delete_reminder(self, reminder_id: int) -> bool:
        with self._tx() as cur:
            cur.execute("DELETE FROM proactive_reminders WHERE reminder_id = %s", (int(reminder_id),))
            return cur.rowcount > 0

    def expire_stale_tasks(self) -> dict[str, int]:
        """Auto-expire past one-off digests & reminders, wake finished snoozes, and advance recurring reminders."""
        counts = {"digests_expired": 0, "digests_unsnoozed": 0, "reminders_expired": 0, "reminders_advanced": 0}
        with self._tx() as cur:
            # 1. Wake up snoozed digests whose snooze window ended
            cur.execute(
                """
                UPDATE message_digests
                SET status = 'active', snoozed_until = NULL
                WHERE status = 'snoozed' AND snoozed_until IS NOT NULL AND snoozed_until <= NOW()
                """
            )
            counts["digests_unsnoozed"] = int(cur.rowcount)

            # 2. Auto-expire non-recurring digests past expires_at or older than 36h without explicit future deadline
            cur.execute(
                """
                UPDATE message_digests
                SET status = 'expired', action_today = FALSE, urgency = 'low'
                WHERE status = 'active'
                  AND recurrence = 'none'
                  AND (
                      (expires_at IS NOT NULL AND expires_at < NOW())
                      OR (
                          expires_at IS NULL
                          AND action_today = TRUE
                          AND COALESCE(source_latest_at, created_at) < NOW() - INTERVAL '36 hours'
                      )
                      OR (
                          deadline ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}'
                          AND substring(deadline FROM '^[0-9]{4}-[0-9]{2}-[0-9]{2}')::date < CURRENT_DATE
                      )
                  )
                """
            )
            counts["digests_expired"] = int(cur.rowcount)

            # 3. Auto-expire non-recurring reminders whose due_at + grace (or expires_at) has passed
            cur.execute(
                """
                UPDATE proactive_reminders
                SET status = 'expired'
                WHERE status IN ('pending', 'prep_sent', 'notified')
                  AND recurrence = 'none'
                  AND COALESCE(expires_at, due_at + INTERVAL '6 hours') < NOW()
                """
            )
            counts["reminders_expired"] = int(cur.rowcount)

            # 4. Auto-advance recurring reminders whose occurrence passed >30 min ago
            cur.execute(
                """
                SELECT reminder_id, due_at, recurrence
                FROM proactive_reminders
                WHERE status IN ('pending', 'prep_sent', 'notified')
                  AND recurrence <> 'none'
                  AND due_at < NOW() - INTERVAL '30 minutes'
                """
            )
            now_utc = dt.datetime.now(dt.timezone.utc)
            for rid, due_dt, recur in cur.fetchall():
                nxt = due_dt
                guard = 0
                while nxt < now_utc and guard < 400:
                    nxt = self._advance_recurrence_dt(nxt, str(recur))
                    guard += 1
                cur.execute(
                    "UPDATE proactive_reminders SET due_at = %s, status = 'pending', notified_at = NULL WHERE reminder_id = %s",
                    (nxt, int(rid)),
                )
                counts["reminders_advanced"] += 1
        return counts

    def update_digest_lifecycle(
        self,
        digest_id: int,
        *,
        action: str = "done",
        recurrence: str | None = None,
        snooze_hours: int = 24,
    ) -> dict[str, Any]:
        """Update task status/snooze/recurrence on a `message_digests` action item."""
        act = (action or "done").strip().lower()
        with self._tx() as cur:
            if recurrence is not None:
                rec = recurrence.strip().lower()
                if rec not in ("none", "daily", "weekly", "monthly", "yearly"):
                    raise ValueError(f"Nieprawidłowa powtarzalność: {recurrence!r}")
                cur.execute(
                    """
                    UPDATE message_digests
                    SET recurrence = %s,
                        status = CASE WHEN %s <> 'none' THEN 'active' ELSE status END,
                        expires_at = CASE WHEN %s <> 'none' THEN NULL ELSE expires_at END
                    WHERE digest_id = %s
                    """,
                    (rec, rec, rec, int(digest_id)),
                )
            if act == "done":
                cur.execute(
                    "UPDATE message_digests SET status = 'done', action_today = FALSE, urgency = 'low', snoozed_until = NULL WHERE digest_id = %s",
                    (int(digest_id),),
                )
            elif act == "dismissed":
                cur.execute(
                    "UPDATE message_digests SET status = 'dismissed', action_today = FALSE, urgency = 'low', snoozed_until = NULL WHERE digest_id = %s",
                    (int(digest_id),),
                )
            elif act == "snooze":
                hrs = max(1, min(int(snooze_hours or 24), 168))
                cur.execute(
                    """
                    UPDATE message_digests
                    SET status = 'snoozed',
                        snoozed_until = NOW() + (%s || ' hours')::interval,
                        expires_at = NOW() + (%s || ' hours')::interval
                    WHERE digest_id = %s
                    """,
                    (hrs, hrs + 24, int(digest_id)),
                )
            elif act == "active":
                cur.execute(
                    """
                    UPDATE message_digests
                    SET status = 'active', action_today = TRUE, urgency = 'high',
                        snoozed_until = NULL,
                        expires_at = CASE WHEN recurrence = 'none' THEN NOW() + INTERVAL '24 hours' ELSE NULL END
                    WHERE digest_id = %s
                    """,
                    (int(digest_id),),
                )
            elif act != "recurrence_only":
                raise ValueError(f"Nieobsługiwana akcja zadania: {action!r}")
            return {"updated": cur.rowcount > 0, "digest_id": int(digest_id), "action": act}

    def list_active_action_digests(
        self,
        *,
        include_vaults: bool = False,
        include_expired: bool = False,
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        """List active 'co na dzisiaj' chat tasks (with optional expired/snoozed history) for Proactivity UI."""
        clauses = ["(action_today = TRUE OR status IN ('snoozed', 'active') AND deadline IS NOT NULL)"]
        if not include_vaults:
            clauses.append("scope = 'HOUSEHOLD'")
        if not include_expired:
            clauses.append(
                "status IN ('active', 'snoozed') "
                "AND (recurrence <> 'none' OR expires_at IS NULL OR expires_at >= NOW())"
            )
        with self._tx() as cur:
            cur.execute(
                f"""
                SELECT digest_id, platform, chat_name, owner_user_id, scope, action_today, urgency,
                       summary, deadline, status, recurrence, expires_at, snoozed_until,
                       COALESCE(source_latest_at, created_at) AS eff_ts
                FROM message_digests
                WHERE {' AND '.join(clauses)}
                ORDER BY
                    CASE WHEN status = 'active' AND action_today THEN 0 WHEN status = 'snoozed' THEN 1 ELSE 2 END,
                    eff_ts DESC
                LIMIT %s
                """,
                (max(1, min(int(limit), 100)),),
            )
            return [
                {
                    "id": int(r[0]),
                    "platform": str(r[1]),
                    "chat_name": str(r[2]),
                    "owner": str(r[3]),
                    "scope": str(r[4] or "HOUSEHOLD"),
                    "action_today": bool(r[5]),
                    "urgency": str(r[6]),
                    "summary": str(r[7]),
                    "deadline": r[8],
                    "status": str(r[9] or "active"),
                    "recurrence": str(r[10] or "none"),
                    "expires_at": r[11].isoformat() if r[11] else None,
                    "snoozed_until": r[12].isoformat() if r[12] else None,
                    "source_ts": r[13].isoformat() if r[13] else None,
                }
                for r in cur.fetchall()
            ]

    def recent_urgent_digests_all_scopes(self, *, hours: int = 36, limit: int = 20) -> list[dict[str, Any]]:
        """Fetch active, non-expired, non-snoozed `action_today=TRUE` message digests across all scopes."""
        with self._tx() as cur:
            cur.execute(
                """
                SELECT d.digest_id, d.platform, d.chat_id, d.chat_name, d.owner_user_id, d.scope,
                       d.flags, d.action_today, d.urgency, d.summary, d.deadline, d.created_at,
                       COALESCE(
                           d.is_group,
                           (
                               SELECT bool_or(ma.is_group)
                               FROM messages_archive ma
                               WHERE ma.msg_id = ANY(d.source_msg_ids)
                           ),
                           (
                               SELECT bool_or(ma.is_group)
                               FROM messages_archive ma
                               WHERE ma.platform = d.platform
                                 AND (ma.canonical_chat_id = d.chat_id OR ma.chat_id = d.chat_id)
                           )
                       ) AS resolved_is_group,
                       COALESCE(
                           NULLIF(
                               (
                                   SELECT MAX(ma.canonical_chat_id)
                                   FROM messages_archive ma
                                   WHERE ma.msg_id = ANY(d.source_msg_ids)
                                     AND ma.canonical_chat_id IS NOT NULL
                               ),
                               ''
                           ),
                           NULLIF(
                               (
                                   SELECT MAX(ma.canonical_chat_id)
                                   FROM messages_archive ma
                                   WHERE ma.platform = d.platform
                                     AND (ma.canonical_chat_id = d.chat_id OR ma.chat_id = d.chat_id)
                                     AND ma.canonical_chat_id IS NOT NULL
                               ),
                               ''
                           ),
                           d.chat_id
                       ) AS resolved_canonical_chat_id
                FROM message_digests d
                WHERE d.action_today = TRUE
                  AND d.status = 'active'
                  AND (d.recurrence <> 'none' OR d.expires_at IS NULL OR d.expires_at >= NOW())
                  AND (d.snoozed_until IS NULL OR d.snoozed_until <= NOW())
                  AND COALESCE(d.source_latest_at, d.created_at) >= NOW() - (%s || ' hours')::interval
                ORDER BY COALESCE(d.source_latest_at, d.created_at) DESC
                LIMIT %s
                """,
                (int(max(1, hours)), int(max(1, limit))),
            )
            return [
                {
                    "digest_id": int(r[0]),
                    "platform": str(r[1]),
                    "chat_id": str(r[2]),
                    "chat_name": str(r[3]),
                    "owner": str(r[4]),
                    "scope": str(r[5] or "HOUSEHOLD"),
                    "flags": list(r[6] or []),
                    "action_today": bool(r[7]),
                    "urgency": str(r[8]),
                    "summary": str(r[9]),
                    "deadline": r[10],
                    "created_at": r[11],
                    "is_group": (bool(r[12]) if r[12] is not None else None),
                    "canonical_chat_id": str(r[13] or r[2] or ""),
                }
                for r in cur.fetchall()
            ]

    # ------------------------------------------------------------------
    # Selective Category Deletion & Per-Item Edit / Delete in Memory Browser
    # ------------------------------------------------------------------

    def admin_selective_wipe(
        self,
        *,
        categories: Sequence[str],
        dry_run: bool = True,
        include_vaults: bool = False,
    ) -> dict[str, Any]:
        """Preview or delete any chosen subset of data categories while always preserving persons & chat logins."""
        valid = {"l1", "l2", "l3", "kg", "messages", "digests", "proactive", "router", "kb_jobs", "audit", "overrides"}
        chosen = sorted({str(c).strip().lower() for c in categories if str(c).strip().lower() in valid})
        if not chosen:
            raise ValueError("Wybierz przynajmniej jedną kategorię danych do usunięcia")

        counts: dict[str, int] = {}

        def _do(cur: Any, table: str, where_pub: str = "TRUE") -> int:
            if dry_run:
                cur.execute(f"SELECT COUNT(*) FROM {table} WHERE {where_pub}")
                return int(cur.fetchone()[0])
            cur.execute(f"SELECT COUNT(*) FROM {table} WHERE {where_pub}")
            pub_n = int(cur.fetchone()[0])
            if include_vaults:
                cur.execute(f"DELETE FROM {table}")
            else:
                cur.execute(f"DELETE FROM {table} WHERE {where_pub}")
            return pub_n

        with self._tx() as cur:
            if "l1" in chosen:
                counts["l1"] = _do(cur, "memory_l1", "scope NOT LIKE 'PRIVATE:%%'")
            if "l2" in chosen:
                if not dry_run:
                    if include_vaults:
                        cur.execute("UPDATE memory_l1 SET session_id = NULL WHERE session_id IS NOT NULL")
                        cur.execute("UPDATE messages_archive SET l2_session_id = NULL, compressed_to_l2 = FALSE WHERE l2_session_id IS NOT NULL")
                    else:
                        cur.execute(
                            "UPDATE memory_l1 SET session_id = NULL WHERE session_id IN (SELECT session_id FROM memory_l2 WHERE scope NOT LIKE 'PRIVATE:%%')"
                        )
                        cur.execute(
                            "UPDATE messages_archive SET l2_session_id = NULL, compressed_to_l2 = FALSE WHERE l2_session_id IN (SELECT session_id FROM memory_l2 WHERE scope NOT LIKE 'PRIVATE:%%')"
                        )
                counts["l2"] = _do(cur, "memory_l2", "scope NOT LIKE 'PRIVATE:%%'")
            if "l3" in chosen:
                counts["l3"] = _do(cur, "memory_l3", "scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(flags))")
            if "kg" in chosen:
                counts["kg_entities"] = _do(cur, "kg_entities", "scope NOT LIKE 'PRIVATE:%%'")
                counts["kg_relations"] = _do(cur, "kg_relations", "scope NOT LIKE 'PRIVATE:%%'")
            if "messages" in chosen:
                counts["messages"] = _do(cur, "messages_archive", "scope NOT LIKE 'PRIVATE:%%'")
            if "digests" in chosen:
                counts["digests"] = _do(cur, "message_digests", "scope NOT LIKE 'PRIVATE:%%'")
            if "proactive" in chosen:
                counts["reminders"] = _do(cur, "proactive_reminders", "scope NOT LIKE 'PRIVATE:%%'")
                counts["notifications"] = _do(cur, "notifications", "scope NOT LIKE 'PRIVATE:%%'")
            if "router" in chosen:
                counts["router_queue"] = _do(cur, "router_training_queue")
                counts["router_examples"] = _do(cur, "router_training_examples")
            if "kb_jobs" in chosen:
                counts["kb_jobs"] = _do(cur, "kb_jobs")
            if "audit" in chosen:
                counts["actions_log"] = _do(cur, "actions_log")
                counts["egress_log"] = _do(cur, "egress_log")
                counts["bridge_health"] = _do(cur, "bridge_health")
                if include_vaults and not dry_run:
                    cur.execute("DELETE FROM vault_access_log")
            if "overrides" in chosen:
                counts["chat_scope_overrides"] = _do(cur, "chat_scope_overrides", "scope NOT LIKE 'PRIVATE:%%'")

        counts["total"] = sum(counts.values())
        return {
            "dry_run": dry_run,
            "categories": chosen,
            "counts": counts,
            "vaults_included": bool(include_vaults),
            "persons_preserved": True,
            "chat_logins_preserved": True,
        }

    def admin_list_l1_for_speaker_attribution(
        self,
        *,
        speaker_filter: str = "unknown",
        query: str = "",
        limit: int = 60,
        include_vaults: bool = False,
        date_from: str = "",
        date_to: str = "",
    ) -> list[dict[str, Any]]:
        """List recent `memory_l1` voice utterances for post-factum speaker attribution (never touches biometric vectors)."""
        lim = max(1, min(int(limit), 200))
        sp_f = (speaker_filter or "").strip().lower()
        q = (query or "").strip()
        df_s = (date_from or "").strip()[:10]
        dt_s = (date_to or "").strip()[:10]
        conds: list[str] = []
        params: list[Any] = []
        if not include_vaults:
            conds.append("scope NOT LIKE 'PRIVATE:%%'")
        if df_s and re.fullmatch(r"\d{4}-\d{2}-\d{2}", df_s):
            conds.append("ts::date >= %s::date")
            params.append(df_s)
        if dt_s and re.fullmatch(r"\d{4}-\d{2}-\d{2}", dt_s):
            conds.append("ts::date <= %s::date")
            params.append(dt_s)
        sp_tokens = [x.strip().lower() for x in sp_f.split(",") if x.strip() and x.strip().lower() != "all"]
        if sp_tokens:
            sp_or: list[str] = []
            exact_sp: list[str] = []
            for tok in sp_tokens:
                if tok == "unknown":
                    sp_or.append(
                        "(speaker IS NULL OR TRIM(speaker) = '' OR LOWER(speaker) IN ('unknown', 'nieznany', 'guest', 'gosc', 'gość') OR LOWER(speaker) LIKE 'speaker\\_%%' ESCAPE '\\')"
                    )
                elif tok == "clusters":
                    sp_or.append("LOWER(speaker) LIKE 'speaker\\_%%' ESCAPE '\\'")
                else:
                    exact_sp.append(tok)
            if exact_sp:
                sp_or.append("LOWER(speaker) = ANY(%s)")
                params.append(exact_sp)
            if sp_or:
                conds.append("(" + " OR ".join(sp_or) + ")")
        if q:
            conds.append("(COALESCE(text_refined, text) ILIKE %s OR zone ILIKE %s OR speaker ILIKE %s)")
            like = f"%{q}%"
            params.extend([like, like, like])
        where_sql = " AND ".join(conds) if conds else "TRUE"
        params.append(lim)
        with self._tx() as cur:
            cur.execute(
                f"""
                SELECT utterance_id, zone, speaker, COALESCE(text_refined, text) AS eff_text,
                       ts, session_id, scope, node_id, stt_model_fast, confidence
                FROM memory_l1
                WHERE {where_sql}
                ORDER BY ts DESC
                LIMIT %s
                """,
                tuple(params),
            )
            return [
                {
                    "utterance_id": int(r[0]),
                    "zone": str(r[1] or ""),
                    "speaker": str(r[2] or "unknown"),
                    "speaker_display_name": (
                        f"Osoba#{m.group(1)}"
                        if (m := re.match(r"^speaker_([1-9]\d*)$", str(r[2] or "").strip().lower()))
                        else str(r[2] or "unknown")
                    ),
                    "text": str(r[3] or ""),
                    "ts": r[4].isoformat() if r[4] else None,
                    "session_id": r[5],
                    "scope": str(r[6] or "HOUSEHOLD"),
                    "node_id": str(r[7] or ""),
                    "stt_model": str(r[8] or ""),
                    "confidence": round(float(r[9]), 3) if r[9] is not None else None,
                }
                for r in cur.fetchall()
            ]

    def admin_reassign_l1_speaker(
        self,
        utterance_ids: Sequence[Any],
        person_id: str,
        *,
        allow_vaults: bool = False,
    ) -> dict[str, Any]:
        """Retroactively update `memory_l1.speaker` for one or more utterances and mark parent L2 sessions for recompress."""
        pid = (person_id or "").strip().lower()
        if not pid or pid == "auto":
            raise ValueError("Wybierz docelową osobę z katalogu")
        ids: list[int] = []
        for raw in utterance_ids or ():
            try:
                ids.append(int(raw))
            except (TypeError, ValueError):
                continue
        ids = sorted(set(ids))
        if not ids:
            raise ValueError("Wymagana lista utterance_ids")
        with self._tx() as cur:
            if not allow_vaults:
                cur.execute(
                    "SELECT utterance_id FROM memory_l1 WHERE utterance_id = ANY(%s) AND scope LIKE 'PRIVATE:%%'",
                    (ids,),
                )
                blocked = [int(r[0]) for r in cur.fetchall()]
                if blocked:
                    raise PermissionError("Zmiana mówcy w wpisie z sejfu wymaga trybu Debug")
            cur.execute(
                """
                UPDATE memory_l1
                SET speaker = %s
                WHERE utterance_id = ANY(%s)
                RETURNING utterance_id, session_id
                """,
                (pid, ids),
            )
            updated_rows = cur.fetchall()
            sess_ids = sorted({str(r[1]) for r in updated_rows if r[1]})
            if sess_ids:
                cur.execute(
                    "UPDATE memory_l2 SET needs_recompress = TRUE WHERE session_id = ANY(%s)",
                    (sess_ids,),
                )
        return {
            "ok": True,
            "person_id": pid,
            "updated": len(updated_rows),
            "utterance_ids": [int(r[0]) for r in updated_rows],
            "l2_marked_recompress": len(sess_ids),
        }

    def admin_promote_speaker_cluster(
        self,
        cluster_id: str,
        target_person_id: str,
        target_display_name: str,
        *,
        allow_vaults: bool = False,
    ) -> dict[str, Any]:
        """Retroactively rewrite an unknown speaker cluster (`speaker_N` / `Osoba#N`) across L1, L2, L3, and KG.

        Works both for promoting `Osoba#N` -> known catalog person (`marta` / `Marta`) AND for
        merging `Osoba#A` -> `Osoba#B` (`speaker_3` -> `speaker_1` / `Osoba#1`).
        """
        cid = (cluster_id or "").strip().lower()
        m_cid = re.match(r"^speaker_([1-9]\d*)$", cid)
        if not m_cid:
            raise ValueError(f"Nieprawidłowy identyfikator klastra: {cluster_id!r}")
        pid = (target_person_id or "").strip().lower()
        if not pid or pid in ("auto", "unknown") or pid == cid:
            raise ValueError(f"Nieprawidłowy docelowy person_id: {target_person_id!r}")
        disp = (target_display_name or "").strip() or pid
        display_alias = f"Osoba#{m_cid.group(1)}"
        alias_lower = display_alias.lower()
        # Exact non-prefix token matcher so `speaker_1`/`Osoba#1` NEVER mangles `speaker_10`/`Osoba#10`!
        token_re = re.compile(
            rf"(?<![A-Za-z0-9_])(?:{re.escape(cid)}|{re.escape(display_alias)})(?![0-9])",
            re.IGNORECASE,
        )

        def _replace_prose(text: str | None) -> tuple[str | None, bool]:
            if not text:
                return text, False
            new_t = token_re.sub(disp, text)
            return new_t, new_t != text

        def _replace_json_recursive(val: Any) -> tuple[Any, bool]:
            if isinstance(val, str):
                low = val.strip().lower()
                if low == cid:
                    return pid, True
                if low == alias_lower:
                    return disp, True
                new_s = token_re.sub(disp, val)
                return new_s, new_s != val
            if isinstance(val, list):
                changed_any = False
                out_list = []
                for item in val:
                    nv, ch = _replace_json_recursive(item)
                    if ch:
                        changed_any = True
                    out_list.append(nv)
                return out_list, changed_any
            if isinstance(val, dict):
                changed_any = False
                out_dict: dict[str, Any] = {}
                for k, v in val.items():
                    nk = pid if str(k).strip().lower() == cid else (disp if str(k).strip().lower() == alias_lower else k)
                    if nk != k:
                        changed_any = True
                    nv, ch = _replace_json_recursive(v)
                    if ch:
                        changed_any = True
                    out_dict[nk] = nv
                return out_dict, changed_any
            return val, False

        l1_updated = 0
        l2_updated = 0
        l2_recompress_ids: set[str] = set()
        l3_updated = 0
        kg_entities_updated = 0
        kg_relations_updated = 0

        scope_clause = "" if allow_vaults else " AND scope NOT LIKE 'PRIVATE:%%'"
        like_cid = f"%{cid}%"
        like_alias = f"%{display_alias}%"

        with self._tx() as cur:
            # 1. memory_l1: exact speaker rewrite + mark parent L2 sessions for recompress
            cur.execute(
                f"""
                UPDATE memory_l1
                SET speaker = %s
                WHERE LOWER(speaker) = %s{scope_clause}
                RETURNING utterance_id, session_id
                """,
                (pid, cid),
            )
            l1_rows = cur.fetchall()
            l1_updated = len(l1_rows)
            for _uid, sid in l1_rows:
                if sid:
                    l2_recompress_ids.add(str(sid))

            # 2. memory_l2: participants, positions, active_topic, rolling_summary
            cur.execute(
                f"""
                SELECT session_id, active_topic, participants, positions, rolling_summary
                FROM memory_l2
                WHERE (
                    participants::text ILIKE %s OR participants::text ILIKE %s
                    OR positions::text ILIKE %s OR positions::text ILIKE %s
                    OR COALESCE(active_topic, '') ILIKE %s OR COALESCE(active_topic, '') ILIKE %s
                    OR COALESCE(rolling_summary, '') ILIKE %s OR COALESCE(rolling_summary, '') ILIKE %s
                ){scope_clause}
                """,
                (like_cid, like_alias, like_cid, like_alias, like_cid, like_alias, like_cid, like_alias),
            )
            for sid, topic, parts, positions, summary in cur.fetchall():
                new_topic, ch_topic = _replace_prose(topic)
                new_summary, ch_sum = _replace_prose(summary)
                new_parts_raw, ch_parts = _replace_json_recursive(parts if isinstance(parts, list) else [])
                # Deduplicate participants preserving order
                dedup_parts: list[Any] = []
                seen_p: set[str] = set()
                for item in new_parts_raw:
                    key = str(item).strip().lower()
                    if key and key in seen_p:
                        ch_parts = True
                        continue
                    if key:
                        seen_p.add(key)
                    dedup_parts.append(item)
                new_pos, ch_pos = _replace_json_recursive(positions)
                if ch_topic or ch_sum or ch_parts or ch_pos:
                    cur.execute(
                        """
                        UPDATE memory_l2
                        SET active_topic = %s,
                            participants = %s::jsonb,
                            positions = %s::jsonb,
                            rolling_summary = %s,
                            needs_recompress = TRUE,
                            updated_at = NOW()
                        WHERE session_id = %s
                        """,
                        (
                            new_topic,
                            json.dumps(dedup_parts, ensure_ascii=False),
                            json.dumps(new_pos, ensure_ascii=False),
                            new_summary,
                            str(sid),
                        ),
                    )
                    l2_updated += 1
                    l2_recompress_ids.add(str(sid))

            if l2_recompress_ids:
                cur.execute(
                    "UPDATE memory_l2 SET needs_recompress = TRUE WHERE session_id = ANY(%s)",
                    (sorted(l2_recompress_ids),),
                )

            # 3. memory_l3: owner_id, source, content
            cur.execute(
                f"""
                SELECT fact_id, owner_id, source, content
                FROM memory_l3
                WHERE (
                    LOWER(owner_id) = %s
                    OR source ILIKE %s OR source ILIKE %s
                    OR content ILIKE %s OR content ILIKE %s
                ){scope_clause}
                """,
                (cid, like_cid, like_alias, like_cid, like_alias),
            )
            for fid, owner_id, src_str, content in cur.fetchall():
                new_owner = pid if str(owner_id or "").strip().lower() in (cid, alias_lower) else owner_id
                new_src = token_re.sub(pid, str(src_str or ""))
                new_content, ch_c = _replace_prose(content)
                if new_owner != owner_id or new_src != (src_str or "") or ch_c:
                    cur.execute(
                        "UPDATE memory_l3 SET owner_id = %s, source = %s, content = %s WHERE fact_id = %s",
                        (new_owner, new_src, new_content, int(fid)),
                    )
                    l3_updated += 1

            # 4. Knowledge Graph entities & links (rename or merge safely on UNIQUE (kind, name))
            cur.execute(
                f"""
                SELECT entity_id, kind, name
                FROM kg_entities
                WHERE LOWER(name) IN (%s, %s){scope_clause}
                """,
                (cid, alias_lower),
            )
            for eid, kind, _ename in cur.fetchall():
                cur.execute(
                    "SELECT entity_id FROM kg_entities WHERE kind = %s AND LOWER(name) = LOWER(%s) LIMIT 1",
                    (kind, disp),
                )
                existing = cur.fetchone()
                if existing and int(existing[0]) != int(eid):
                    target_eid = int(existing[0])
                    cur.execute(
                        """
                        INSERT INTO kg_entity_links (entity_id, target_type, target_id, scope)
                        SELECT %s, target_type, target_id, scope
                        FROM kg_entity_links
                        WHERE entity_id = %s
                        ON CONFLICT (entity_id, target_type, target_id) DO NOTHING
                        """,
                        (target_eid, int(eid)),
                    )
                    cur.execute("DELETE FROM kg_entities WHERE entity_id = %s", (int(eid),))
                else:
                    cur.execute(
                        "UPDATE kg_entities SET name = %s, updated_at = NOW() WHERE entity_id = %s",
                        (disp, int(eid)),
                    )
                kg_entities_updated += 1

            # 5. Knowledge Graph relations (merge safely on UNIQUE (subject_name, predicate, object_name))
            cur.execute(
                f"""
                SELECT relation_id, subject_name, predicate, object_name, scope, created_by, confirmed
                FROM kg_relations
                WHERE (LOWER(subject_name) IN (%s, %s) OR LOWER(object_name) IN (%s, %s)){scope_clause}
                """,
                (cid, alias_lower, cid, alias_lower),
            )
            for rel_id, subj, pred, obj, r_scope, created_by, confirmed in cur.fetchall():
                new_subj = disp if str(subj or "").strip().lower() in (cid, alias_lower) else subj
                new_obj = disp if str(obj or "").strip().lower() in (cid, alias_lower) else obj
                cur.execute("DELETE FROM kg_relations WHERE relation_id = %s", (int(rel_id),))
                if str(new_subj or "").strip().lower() != str(new_obj or "").strip().lower():
                    cur.execute(
                        """
                        INSERT INTO kg_relations (subject_name, predicate, object_name, scope, created_by, confirmed)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        ON CONFLICT (subject_name, predicate, object_name) DO NOTHING
                        """,
                        (new_subj, pred, new_obj, r_scope, created_by, bool(confirmed)),
                    )
                kg_relations_updated += 1

        return {
            "ok": True,
            "cluster_id": cid,
            "display_alias": display_alias,
            "target_person_id": pid,
            "target_display_name": disp,
            "l1_updated": l1_updated,
            "l2_updated": l2_updated,
            "l2_marked_recompress": len(l2_recompress_ids),
            "l3_updated": l3_updated,
            "kg_entities_updated": kg_entities_updated,
            "kg_relations_updated": kg_relations_updated,
        }

    def admin_update_memory_item(
        self,
        *,
        layer: str,
        item_id: Any,
        updates: dict[str, Any],
        allow_vaults: bool = False,
        embedder: Any = None,
    ) -> dict[str, Any]:
        """Edit an individual record in L1, L2, L3, messages_archive, or message_digests."""
        lay = (layer or "").strip().lower()
        u = dict(updates or {})
        with self._tx() as cur:
            if lay == "l1":
                uid = int(item_id)
                cur.execute("SELECT scope, session_id FROM memory_l1 WHERE utterance_id = %s", (uid,))
                row = cur.fetchone()
                if not row:
                    raise ValueError(f"Nie znaleziono wypowiedzi L1 #{uid}")
                if str(row[0] or "").startswith("PRIVATE:") and not allow_vaults:
                    raise PermissionError("Edycja wpisu z sejfu wymaga trybu Debug")
                txt = str(u.get("text") or "").strip()
                if not txt:
                    raise ValueError("Treść wypowiedzi L1 nie może być pusta")
                speaker = str(u.get("speaker") or "").strip()
                zone = str(u.get("zone") or "").strip()
                cur.execute(
                    """
                    UPDATE memory_l1
                    SET text = %s,
                        text_refined = %s,
                        speaker = COALESCE(NULLIF(%s, ''), speaker),
                        zone = COALESCE(NULLIF(%s, ''), zone)
                    WHERE utterance_id = %s
                    """,
                    (txt, txt, speaker, zone, uid),
                )
                if row[1]:
                    cur.execute("UPDATE memory_l2 SET needs_recompress = TRUE WHERE session_id = %s", (row[1],))
                return {"updated": True, "layer": "l1", "id": uid}

            if lay == "l2":
                sid = str(item_id).strip()
                cur.execute("SELECT scope FROM memory_l2 WHERE session_id = %s", (sid,))
                row = cur.fetchone()
                if not row:
                    raise ValueError(f"Nie znaleziono wątku L2: {sid}")
                if str(row[0] or "").startswith("PRIVATE:") and not allow_vaults:
                    raise PermissionError("Edycja wątku z sejfu wymaga trybu Debug")
                topic = str(u.get("topic") or "").strip()
                summary = str(u.get("summary") or "").strip()
                zone = str(u.get("zone") or "").strip()
                parts_raw = u.get("participants")
                if isinstance(parts_raw, str):
                    parts = [p.strip() for p in parts_raw.split(",") if p.strip()]
                elif isinstance(parts_raw, list):
                    parts = [str(p).strip() for p in parts_raw if str(p).strip()]
                else:
                    parts = None
                cur.execute(
                    """
                    UPDATE memory_l2
                    SET active_topic = %s,
                        rolling_summary = %s,
                        zone = COALESCE(NULLIF(%s, ''), zone),
                        participants = COALESCE(%s::jsonb, participants),
                        updated_at = NOW()
                    WHERE session_id = %s
                    """,
                    (topic, summary, zone, json.dumps(parts, ensure_ascii=False) if parts is not None else None, sid),
                )
                if embedder is not None and (topic or summary):
                    try:
                        vec = embedder.embed_passage(f"{topic}\n{summary}".strip())
                        cur.execute("UPDATE memory_l2 SET embedding = %s::vector WHERE session_id = %s", (format_pgvector(vec), sid))
                    except Exception:
                        pass
                return {"updated": True, "layer": "l2", "id": sid}

            if lay == "l3":
                fid = int(item_id)
                cur.execute("SELECT scope, flags, source_occurred_at, created_at FROM memory_l3 WHERE fact_id = %s", (fid,))
                row = cur.fetchone()
                if not row:
                    raise ValueError(f"Nie znaleziono faktu L3 #{fid}")
                if (str(row[0] or "").startswith("PRIVATE:") or "SECRET" in (row[1] or [])) and not allow_vaults:
                    raise PermissionError("Edycja faktu z sejfu wymaga trybu Debug")
                content = str(u.get("content") or "").strip()
                if not content:
                    raise ValueError("Treść faktu L3 nie może być pusta")
                category = str(u.get("category") or "").strip()
                source = str(u.get("source") or "").strip()
                confirmed = u.get("confirmed")
                raw_fd = u.get("fact_date")
                fd_sql = ""
                fd_params: list[Any] = []
                if "fact_date" in u:
                    parsed_fd = parse_iso_date(raw_fd)
                    if parsed_fd is not None:
                        fd_sql = ", fact_date = %s, fact_date_source = 'manual'"
                        fd_params.append(parsed_fd)
                    elif str(raw_fd or "").strip() == "":
                        rec_d, rec_src, _ = resolve_l3_fact_dates(
                            content=content,
                            source_occurred_at=row[2],
                            created_at=row[3],
                        )
                        fd_sql = ", fact_date = %s, fact_date_source = %s"
                        fd_params.extend([rec_d, rec_src])
                cur.execute(
                    f"""
                    UPDATE memory_l3
                    SET content = %s,
                        category = COALESCE(NULLIF(%s, ''), category),
                        source = COALESCE(NULLIF(%s, ''), source),
                        confirmed = COALESCE(%s, confirmed){fd_sql}
                    WHERE fact_id = %s
                    """,
                    (content, category, source, bool(confirmed) if confirmed is not None else None, *fd_params, fid),
                )
                if embedder is not None:
                    try:
                        vec = embedder.embed_passage(content)
                        cur.execute("UPDATE memory_l3 SET embedding = %s::vector WHERE fact_id = %s", (format_pgvector(vec), fid))
                    except Exception:
                        pass
                return {"updated": True, "layer": "l3", "id": fid}

            if lay == "messages":
                mid = int(item_id)
                cur.execute("SELECT scope FROM messages_archive WHERE msg_id = %s", (mid,))
                row = cur.fetchone()
                if not row:
                    raise ValueError(f"Nie znaleziono wiadomości #{mid}")
                if str(row[0] or "").startswith("PRIVATE:") and not allow_vaults:
                    raise PermissionError("Edycja wiadomości z sejfu wymaga trybu Debug")
                content = str(u.get("content") or "").strip()
                if not content:
                    raise ValueError("Treść wiadomości nie może być pusta")
                chat_name = str(u.get("chat_name") or "").strip()
                sender_name = str(u.get("sender_name") or "").strip()
                cur.execute(
                    """
                    UPDATE messages_archive
                    SET content = %s,
                        chat_name = COALESCE(NULLIF(%s, ''), chat_name),
                        sender_name = COALESCE(NULLIF(%s, ''), sender_name)
                    WHERE msg_id = %s
                    """,
                    (content, chat_name, sender_name, mid),
                )
                return {"updated": True, "layer": "messages", "id": mid}

            if lay == "digests":
                did = int(item_id)
                cur.execute("SELECT scope FROM message_digests WHERE digest_id = %s", (did,))
                row = cur.fetchone()
                if not row:
                    raise ValueError(f"Nie znaleziono streszczenia #{did}")
                if str(row[0] or "").startswith("PRIVATE:") and not allow_vaults:
                    raise PermissionError("Edycja streszczenia z sejfu wymaga trybu Debug")
                summary = str(u.get("summary") or "").strip()
                if not summary:
                    raise ValueError("Treść streszczenia nie może być pusta")
                deadline = str(u.get("deadline") or "").strip() or None
                action_today = u.get("action_today")
                status = str(u.get("status") or "").strip().lower()
                recurrence = str(u.get("recurrence") or "").strip().lower()
                if status and status not in ("active", "done", "dismissed", "expired", "snoozed"):
                    raise ValueError(f"Nieprawidłowy status: {status!r}")
                if recurrence and recurrence not in ("none", "daily", "weekly", "monthly", "yearly"):
                    raise ValueError(f"Nieprawidłowa powtarzalność: {recurrence!r}")
                cur.execute(
                    """
                    UPDATE message_digests
                    SET summary = %s,
                        deadline = %s,
                        action_today = COALESCE(%s, action_today),
                        urgency = CASE WHEN COALESCE(%s, action_today) THEN 'high' ELSE 'low' END,
                        status = COALESCE(NULLIF(%s, ''), status),
                        recurrence = COALESCE(NULLIF(%s, ''), recurrence)
                    WHERE digest_id = %s
                    """,
                    (
                        summary,
                        deadline,
                        bool(action_today) if action_today is not None else None,
                        bool(action_today) if action_today is not None else None,
                        status,
                        recurrence,
                        did,
                    ),
                )
                return {"updated": True, "layer": "digests", "id": did}

        raise ValueError(f"Edycja nie jest obsługiwana dla warstwy: {layer!r}")

    def admin_delete_memory_items(
        self,
        *,
        layer: str,
        item_ids: Sequence[Any],
        allow_vaults: bool = False,
    ) -> dict[str, Any]:
        """Delete one or more individual records from L1, L2, L3, messages, digests, kg, or router."""
        lay = (layer or "").strip().lower()
        ids_raw = [x for x in item_ids if x is not None and str(x).strip() != ""]
        if not ids_raw:
            raise ValueError("Nie wybrano żadnych rekordów do usunięcia")
        vault_guard = "" if allow_vaults else " AND scope NOT LIKE 'PRIVATE:%%'"

        with self._tx() as cur:
            if lay == "l1":
                int_ids = [int(x) for x in ids_raw]
                cur.execute(f"SELECT DISTINCT session_id FROM memory_l1 WHERE utterance_id = ANY(%s) AND session_id IS NOT NULL{vault_guard}", (int_ids,))
                sids = [str(r[0]) for r in cur.fetchall() if r[0]]
                cur.execute(f"DELETE FROM memory_l1 WHERE utterance_id = ANY(%s){vault_guard} RETURNING utterance_id", (int_ids,))
                del_ids = [int(r[0]) for r in cur.fetchall()]
                n = len(del_ids)
                if del_ids:
                    cur.execute(
                        "DELETE FROM sentiment_records WHERE source_kind = 'l1' AND source_id = ANY(%s) RETURNING thread_key",
                        (del_ids,),
                    )
                    tkeys = list({str(r[0]) for r in cur.fetchall() if r[0]})
                    if tkeys:
                        cur.execute(
                            """
                            DELETE FROM sentiment_threads st
                            WHERE st.thread_key = ANY(%s)
                              AND NOT EXISTS (SELECT 1 FROM sentiment_records sr WHERE sr.thread_key = st.thread_key)
                            """,
                            (tkeys,),
                        )
                if sids:
                    cur.execute("UPDATE memory_l2 SET needs_recompress = TRUE WHERE session_id = ANY(%s)", (sids,))
                return {"deleted": n, "layer": "l1"}
            if lay == "l2":
                str_ids = [str(x).strip() for x in ids_raw]
                cur.execute(f"SELECT session_id FROM memory_l2 WHERE session_id = ANY(%s){vault_guard}", (str_ids,))
                allowed_sids = [str(r[0]) for r in cur.fetchall()]
                if allowed_sids:
                    cur.execute("UPDATE memory_l1 SET session_id = NULL WHERE session_id = ANY(%s)", (allowed_sids,))
                    cur.execute("UPDATE messages_archive SET l2_session_id = NULL, compressed_to_l2 = FALSE WHERE l2_session_id = ANY(%s)", (allowed_sids,))
                    cur.execute("DELETE FROM memory_l2 WHERE session_id = ANY(%s)", (allowed_sids,))
                    n = int(cur.rowcount)
                else:
                    n = 0
                return {"deleted": n, "layer": "l2"}
            if lay == "l3":
                int_ids = [int(x) for x in ids_raw]
                sec_guard = "" if allow_vaults else " AND scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(flags))"
                cur.execute(f"DELETE FROM memory_l3 WHERE fact_id = ANY(%s){sec_guard}", (int_ids,))
                return {"deleted": int(cur.rowcount), "layer": "l3"}
            if lay == "messages":
                int_ids = [int(x) for x in ids_raw]
                cur.execute(f"DELETE FROM messages_archive WHERE msg_id = ANY(%s){vault_guard} RETURNING msg_id", (int_ids,))
                del_ids = [int(r[0]) for r in cur.fetchall()]
                if del_ids:
                    cur.execute(
                        "DELETE FROM sentiment_records WHERE source_kind = 'message' AND source_id = ANY(%s) RETURNING thread_key",
                        (del_ids,),
                    )
                    tkeys = list({str(r[0]) for r in cur.fetchall() if r[0]})
                    if tkeys:
                        cur.execute(
                            """
                            DELETE FROM sentiment_threads st
                            WHERE st.thread_key = ANY(%s)
                              AND NOT EXISTS (SELECT 1 FROM sentiment_records sr WHERE sr.thread_key = st.thread_key)
                            """,
                            (tkeys,),
                        )
                return {"deleted": len(del_ids), "layer": "messages"}
            if lay == "digests":
                int_ids = [int(x) for x in ids_raw]
                cur.execute(f"DELETE FROM message_digests WHERE digest_id = ANY(%s){vault_guard}", (int_ids,))
                return {"deleted": int(cur.rowcount), "layer": "digests"}
            if lay == "kg":
                int_ids = [int(x) for x in ids_raw]
                cur.execute(f"DELETE FROM kg_relations WHERE relation_id = ANY(%s){vault_guard}", (int_ids,))
                return {"deleted": int(cur.rowcount), "layer": "kg"}
            if lay == "router":
                int_ids = [int(x) for x in ids_raw]
                cur.execute("DELETE FROM router_training_examples WHERE id = ANY(%s)", (int_ids,))
                return {"deleted": int(cur.rowcount), "layer": "router"}

        raise ValueError(f"Usuwanie pojedynczych wpisów nie jest obsługiwane dla warstwy: {layer!r}")

    # ------------------------------------------------------------------
    # Sentiment Analysis Storage & Aggregation (100% Local)
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_sentiment_channel_targets(
        chat_id: str = "",
        chat_ids: Sequence[str] | None = None,
        zone: str = "",
    ) -> tuple[bool, list[str], list[tuple[str, str]], list[str]]:
        """Parse chat/zone target selectors into `(has_targets, voice_zones, plat_pairs, plain_msg_keys)`.

        Accepts raw chat IDs (`!room`, `wa:...`), voice zone names (`biuro`, `voice:biuro`),
        or disambiguated `platform::channel_key` tokens (e.g. `whatsapp::wa:123`, `voice::biuro`).
        """
        raw_tokens: list[str] = []
        if chat_id and str(chat_id).strip():
            raw_tokens.append(str(chat_id).strip())
        if chat_ids:
            for tok in chat_ids:
                s = str(tok or "").strip()
                if s:
                    raw_tokens.append(s)

        voice_zones: list[str] = []
        plat_pairs: list[tuple[str, str]] = []
        plain_msg_keys: list[str] = []

        z_clean = (zone or "").strip()
        if z_clean:
            voice_zones.append(z_clean[6:] if z_clean.startswith("voice:") else z_clean)

        for tok in raw_tokens:
            if "::" in tok:
                p_part, k_part = tok.split("::", 1)
                p_low = p_part.strip().lower()
                k_val = k_part.strip()
                if not k_val:
                    continue
                if p_low in ("voice", "l1"):
                    voice_zones.append(k_val[6:] if k_val.startswith("voice:") else k_val)
                else:
                    plat_pairs.append((p_low, k_val))
            elif tok.startswith("voice:"):
                z_val = tok[6:].strip()
                if z_val:
                    voice_zones.append(z_val)
            else:
                # Could refer to either a voice zone (e.g. "biuro") or a chat_id / canonical_chat_id
                voice_zones.append(tok)
                plain_msg_keys.append(tok)

        has_targets = bool(z_clean or raw_tokens)
        return (
            has_targets,
            list(dict.fromkeys(voice_zones)),
            list(dict.fromkeys(plat_pairs)),
            list(dict.fromkeys(plain_msg_keys)),
        )

    def list_sentiment_backfill_targets(
        self,
        *,
        include_vaults: bool = True,
        limit: int = 250,
    ) -> list[dict[str, Any]]:
        """List ALL available voice zones & chat channels (scored + unscored) with coverage counters."""
        lim = max(1, min(int(limit), 500))
        out: list[dict[str, Any]] = []
        with self._tx() as cur:
            # 1. Home voice zones (`memory_l1`)
            l1_where = ["COALESCE(NULLIF(BTRIM(u.text_refined), ''), BTRIM(u.text)) <> ''"]
            if not include_vaults:
                l1_where.append("u.scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(u.flags))")
            cur.execute(
                f"""
                SELECT COALESCE(NULLIF(BTRIM(u.zone), ''), 'salon') AS ch_key,
                       COUNT(*) AS total_cnt,
                       COUNT(sr.sentiment_id) FILTER (WHERE sr.thread_key IS NOT NULL) AS scored_cnt,
                       MAX(u.ts) AS latest_at,
                       ARRAY_REMOVE(ARRAY_AGG(DISTINCT NULLIF(BTRIM(u.speaker), '')), NULL) AS speakers
                FROM memory_l1 u
                LEFT JOIN sentiment_records sr
                  ON sr.source_kind = 'l1' AND sr.source_id = u.utterance_id
                WHERE {' AND '.join(l1_where)}
                GROUP BY COALESCE(NULLIF(BTRIM(u.zone), ''), 'salon')
                ORDER BY MAX(u.ts) DESC
                LIMIT %s
                """,
                (lim,),
            )
            for r in cur.fetchall():
                z_key = str(r[0] or "salon")
                tot = int(r[1] or 0)
                sc = int(r[2] or 0)
                out.append(
                    {
                        "source_kind": "l1",
                        "platform": "voice",
                        "chat_id": z_key,
                        "channel_key": z_key,
                        "canonical_chat_id": f"voice:{z_key}",
                        "chat_name": f"Dom: {z_key}",
                        "is_group": False,
                        "owner_user_id": "przemek",
                        "sample_sender_ids": [str(x) for x in (r[4] or []) if x],
                        "total_count": tot,
                        "scored_count": sc,
                        "pending_count": max(0, tot - sc),
                        "latest_at": r[3].isoformat() if r[3] else None,
                    }
                )

            # 2. Archived chat channels (`messages_archive`)
            if len(out) < lim:
                ma_where = ["BTRIM(ma.content) <> ''"]
                if not include_vaults:
                    ma_where.append("ma.scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(ma.flags))")
                cur.execute(
                    f"""
                    SELECT ma.platform,
                           COALESCE(NULLIF(BTRIM(ma.canonical_chat_id), ''), ma.chat_id) AS ch_key,
                           MAX(ma.chat_id) AS rep_chat_id,
                           COALESCE(NULLIF(MAX(BTRIM(ma.chat_name)), ''), MAX(ma.chat_id)) AS chat_name,
                           BOOL_OR(ma.is_group) AS is_group,
                           MAX(ma.owner_user_id) AS owner_user_id,
                           COUNT(*) AS total_cnt,
                           COUNT(sr.sentiment_id) FILTER (WHERE sr.thread_key IS NOT NULL) AS scored_cnt,
                           MAX(ma.sent_at) AS latest_at,
                           ARRAY_REMOVE(ARRAY_AGG(DISTINCT NULLIF(BTRIM(ma.sender_person_id), '')), NULL) AS sender_ids
                    FROM messages_archive ma
                    LEFT JOIN sentiment_records sr
                      ON sr.source_kind = 'message' AND sr.source_id = ma.msg_id
                    WHERE {' AND '.join(ma_where)}
                    GROUP BY ma.platform, COALESCE(NULLIF(BTRIM(ma.canonical_chat_id), ''), ma.chat_id)
                    ORDER BY MAX(ma.sent_at) DESC
                    LIMIT %s
                    """,
                    (lim - len(out),),
                )
                for r in cur.fetchall():
                    plat = str(r[0] or "whatsapp")
                    ch_key = str(r[1] or "")
                    rep_cid = str(r[2] or ch_key)
                    cname = str(r[3] or rep_cid)
                    tot = int(r[6] or 0)
                    sc = int(r[7] or 0)
                    out.append(
                        {
                            "source_kind": "message",
                            "platform": plat,
                            "chat_id": rep_cid,
                            "channel_key": ch_key,
                            "canonical_chat_id": ch_key,
                            "chat_name": cname,
                            "is_group": bool(r[4]),
                            "owner_user_id": str(r[5] or "przemek"),
                            "sample_sender_ids": [str(x) for x in (r[9] or []) if x],
                            "total_count": tot,
                            "scored_count": sc,
                            "pending_count": max(0, tot - sc),
                            "latest_at": r[8].isoformat() if r[8] else None,
                        }
                    )
        return out

    def fetch_pending_sentiment_channels(
        self,
        *,
        days: int | None = None,
        date_from: str = "",
        date_to: str = "",
        platform: str = "",
        chat_id: str = "",
        chat_ids: Sequence[str] | None = None,
        zone: str = "",
        speaker: str = "",
        source_kind: str = "",
        only_groups: bool = False,
        force_recompute: bool = False,
        include_vaults: bool = True,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        """Discover distinct voice zones and chat channels that need thread-level sentiment scoring.

        Supports granular scoping by date range (`days` or `date_from`/`date_to`), `platform`,
        specific `chat_id`/`chat_ids`/`zone`, `speaker` (full channel context preserved),
        `source_kind`, and `only_groups`.
        """
        lim = max(1, min(int(limit), 500))
        d_eff = int(days) if (days is not None and int(days) > 0) else 0
        start_dt, end_dt, _ = self._parse_sentiment_time_bounds(days=d_eff, date_from=date_from, date_to=date_to)
        plat_f = (platform or "").strip().lower()
        sk_f = (source_kind or "").strip().lower()
        sp_f = (speaker or "").strip().lower()
        has_targets, voice_zones, plat_pairs, plain_msg_keys = self._parse_sentiment_channel_targets(
            chat_id=chat_id,
            chat_ids=chat_ids,
            zone=zone,
        )

        include_l1 = (
            sk_f in ("", "l1")
            and plat_f in ("", "voice")
            and not only_groups
            and (not has_targets or bool(voice_zones))
        )
        include_msg = (
            sk_f in ("", "message")
            and plat_f != "voice"
            and (not has_targets or bool(plat_pairs or plain_msg_keys))
        )

        channels: list[dict[str, Any]] = []
        with self._tx() as cur:
            # 1. Home voice zones (`memory_l1`)
            if include_l1:
                l1_where = ["COALESCE(NULLIF(BTRIM(u.text_refined), ''), BTRIM(u.text)) <> ''"]
                l1_params: list[Any] = []
                if not include_vaults:
                    l1_where.append("u.scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(u.flags))")
                if start_dt is not None:
                    l1_where.append("u.ts >= %s")
                    l1_params.append(start_dt)
                if end_dt is not None:
                    l1_where.append("u.ts <= %s")
                    l1_params.append(end_dt)
                if voice_zones:
                    l1_where.append("COALESCE(NULLIF(BTRIM(u.zone), ''), 'salon') = ANY(%s)")
                    l1_params.append(voice_zones)
                if sp_f:
                    l1_where.append("(LOWER(u.speaker) = %s OR LOWER(COALESCE(p.display_name, '')) = %s)")
                    l1_params.extend([sp_f, sp_f])
                if not force_recompute:
                    l1_where.append(
                        "NOT EXISTS (SELECT 1 FROM sentiment_records sr "
                        "WHERE sr.source_kind = 'l1' AND sr.source_id = u.utterance_id AND sr.thread_key IS NOT NULL)"
                    )
                cur.execute(
                    f"""
                    SELECT COALESCE(NULLIF(BTRIM(u.zone), ''), 'salon') AS ch_key,
                           MIN(u.ts) AS min_ts,
                           MAX(u.ts) AS max_ts,
                           COUNT(*) AS pending_cnt
                    FROM memory_l1 u
                    LEFT JOIN persons p ON LOWER(p.person_id) = LOWER(u.speaker)
                    WHERE {' AND '.join(l1_where)}
                    GROUP BY COALESCE(NULLIF(BTRIM(u.zone), ''), 'salon')
                    ORDER BY MAX(u.ts) DESC
                    LIMIT %s
                    """,
                    tuple(l1_params + [lim]),
                )
                for r in cur.fetchall():
                    zk = str(r[0] or "salon")
                    channels.append(
                        {
                            "source_kind": "l1",
                            "platform": "voice",
                            "channel_key": zk,
                            "chat_name": f"Dom: {zk}",
                            "is_group": False,
                            "min_ts": r[1],
                            "max_ts": r[2],
                            "pending_cnt": int(r[3] or 0),
                        }
                    )

            # 2. Chat channels (`messages_archive`)
            if include_msg and len(channels) < lim:
                ma_where = ["BTRIM(ma.content) <> ''"]
                ma_params: list[Any] = []
                if not include_vaults:
                    ma_where.append("ma.scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(ma.flags))")
                if plat_f:
                    ma_where.append("ma.platform = %s")
                    ma_params.append(plat_f)
                if only_groups:
                    ma_where.append("ma.is_group = TRUE")
                if start_dt is not None:
                    ma_where.append("ma.sent_at >= %s")
                    ma_params.append(start_dt)
                if end_dt is not None:
                    ma_where.append("ma.sent_at <= %s")
                    ma_params.append(end_dt)
                if plat_pairs or plain_msg_keys:
                    or_parts: list[str] = []
                    for pp, pk in plat_pairs:
                        or_parts.append(
                            "(ma.platform = %s AND (COALESCE(NULLIF(BTRIM(ma.canonical_chat_id), ''), ma.chat_id) = %s OR ma.chat_id = %s))"
                        )
                        ma_params.extend([pp, pk, pk])
                    if plain_msg_keys:
                        or_parts.append(
                            "(COALESCE(NULLIF(BTRIM(ma.canonical_chat_id), ''), ma.chat_id) = ANY(%s) OR ma.chat_id = ANY(%s))"
                        )
                        ma_params.extend([plain_msg_keys, plain_msg_keys])
                    ma_where.append(f"({' OR '.join(or_parts)})")
                if sp_f:
                    ma_where.append(
                        "(LOWER(COALESCE(ma.sender_person_id, '')) = %s "
                        "OR LOWER(COALESCE(p.display_name, '')) = %s "
                        "OR LOWER(COALESCE(ma.sender_name, '')) = %s)"
                    )
                    ma_params.extend([sp_f, sp_f, sp_f])
                if not force_recompute:
                    ma_where.append(
                        "NOT EXISTS (SELECT 1 FROM sentiment_records sr "
                        "WHERE sr.source_kind = 'message' AND sr.source_id = ma.msg_id AND sr.thread_key IS NOT NULL)"
                    )
                cur.execute(
                    f"""
                    SELECT ma.platform,
                           COALESCE(NULLIF(BTRIM(ma.canonical_chat_id), ''), ma.chat_id) AS ch_key,
                           MIN(ma.sent_at) AS min_ts,
                           MAX(ma.sent_at) AS max_ts,
                           COUNT(*) AS pending_cnt,
                           COALESCE(NULLIF(MAX(BTRIM(ma.chat_name)), ''), MAX(ma.chat_id)) AS chat_name,
                           BOOL_OR(ma.is_group) AS is_group
                    FROM messages_archive ma
                    LEFT JOIN persons p ON LOWER(p.person_id) = LOWER(ma.sender_person_id)
                    WHERE {' AND '.join(ma_where)}
                    GROUP BY ma.platform, COALESCE(NULLIF(BTRIM(ma.canonical_chat_id), ''), ma.chat_id)
                    ORDER BY MAX(ma.sent_at) DESC
                    LIMIT %s
                    """,
                    tuple(ma_params + [lim - len(channels)]),
                )
                for r in cur.fetchall():
                    channels.append(
                        {
                            "source_kind": "message",
                            "platform": str(r[0] or "whatsapp"),
                            "channel_key": str(r[1] or ""),
                            "chat_name": str(r[5] or r[1] or ""),
                            "is_group": bool(r[6]),
                            "min_ts": r[2],
                            "max_ts": r[3],
                            "pending_cnt": int(r[4] or 0),
                        }
                    )
        return channels

    def fetch_sentiment_channel_items(
        self,
        *,
        source_kind: str,
        platform: str,
        channel_key: str,
        since: dt.datetime | None = None,
        until: dt.datetime | None = None,
        days: int | None = None,
        date_from: str = "",
        date_to: str = "",
        include_vaults: bool = True,
        limit: int = 25000,
    ) -> list[dict[str, Any]]:
        """Fetch chronologically ordered utterances/messages for ONE conversation channel with L2 topic/summary context."""
        lim = max(1, min(int(limit), 50000))
        cutoff: dt.datetime | None = since
        end_dt: dt.datetime | None = until
        if cutoff is None and end_dt is None:
            d_eff = int(days) if (days is not None and int(days) > 0) else 0
            cutoff, end_dt, _ = self._parse_sentiment_time_bounds(days=d_eff, date_from=date_from, date_to=date_to)

        out: list[dict[str, Any]] = []
        with self._tx() as cur:
            if source_kind == "l1":
                where = [
                    "COALESCE(NULLIF(BTRIM(u.text_refined), ''), BTRIM(u.text)) <> ''",
                    "COALESCE(NULLIF(BTRIM(u.zone), ''), 'salon') = %s",
                ]
                params: list[Any] = [str(channel_key or "salon")]
                if not include_vaults:
                    where.append("u.scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(u.flags))")
                if cutoff is not None:
                    where.append("u.ts >= %s")
                    params.append(cutoff)
                if end_dt is not None:
                    where.append("u.ts <= %s")
                    params.append(end_dt)
                params.append(lim)
                cur.execute(
                    f"""
                    SELECT u.utterance_id,
                           COALESCE(NULLIF(BTRIM(u.zone), ''), 'salon') AS zone_k,
                           u.speaker,
                           COALESCE(p.display_name, u.speaker) AS speaker_name,
                           COALESCE(NULLIF(BTRIM(u.text_refined), ''), u.text) AS eff_text,
                           u.scope,
                           u.ts,
                           u.session_id,
                           l2.active_topic,
                           l2.rolling_summary,
                           sr.thread_key
                    FROM memory_l1 u
                    LEFT JOIN persons p ON LOWER(p.person_id) = LOWER(u.speaker)
                    LEFT JOIN memory_l2 l2 ON l2.session_id = u.session_id
                    LEFT JOIN sentiment_records sr ON sr.source_kind = 'l1' AND sr.source_id = u.utterance_id
                    WHERE {' AND '.join(where)}
                    ORDER BY u.ts ASC, u.utterance_id ASC
                    LIMIT %s
                    """,
                    tuple(params),
                )
                for r in cur.fetchall():
                    out.append(
                        {
                            "source_kind": "l1",
                            "source_id": int(r[0]),
                            "platform": "voice",
                            "chat_id": str(r[1] or "salon"),
                            "canonical_chat_id": f"voice:{r[1] or 'salon'}",
                            "chat_name": f"Dom: {r[1] or 'salon'}",
                            "is_group": False,
                            "owner_user_id": str(r[2] or "przemek"),
                            "speaker_id": str(r[2] or "unknown"),
                            "speaker_name": str(r[3] or r[2] or "?"),
                            "text": str(r[4] or ""),
                            "scope": str(r[5] or "HOUSEHOLD"),
                            "occurred_at": r[6],
                            "l2_session_id": str(r[7]) if r[7] else None,
                            "l2_topic": str(r[8] or ""),
                            "l2_summary": str(r[9] or ""),
                            "existing_thread_key": str(r[10]) if r[10] else None,
                        }
                    )
            else:
                where = [
                    "BTRIM(ma.content) <> ''",
                    "ma.platform = %s",
                    "COALESCE(NULLIF(BTRIM(ma.canonical_chat_id), ''), ma.chat_id) = %s",
                ]
                params = [str(platform or "whatsapp"), str(channel_key or "")]
                if not include_vaults:
                    where.append("ma.scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(ma.flags))")
                if cutoff is not None:
                    where.append("ma.sent_at >= %s")
                    params.append(cutoff)
                if end_dt is not None:
                    where.append("ma.sent_at <= %s")
                    params.append(end_dt)
                params.append(lim)
                cur.execute(
                    f"""
                    SELECT ma.msg_id,
                           ma.platform,
                           ma.chat_id,
                           COALESCE(NULLIF(BTRIM(ma.canonical_chat_id), ''), ma.chat_id) AS canon_id,
                           ma.chat_name,
                           ma.is_group,
                           ma.owner_user_id,
                           ma.sender_person_id,
                           COALESCE(p.display_name, ma.sender_name, ma.sender_person_id, '?') AS sender_disp,
                           ma.content,
                           ma.scope,
                           ma.sent_at,
                           ma.l2_session_id,
                           l2.active_topic,
                           l2.rolling_summary,
                           sr.thread_key
                    FROM messages_archive ma
                    LEFT JOIN persons p ON LOWER(p.person_id) = LOWER(ma.sender_person_id)
                    LEFT JOIN memory_l2 l2 ON l2.session_id = ma.l2_session_id
                    LEFT JOIN sentiment_records sr ON sr.source_kind = 'message' AND sr.source_id = ma.msg_id
                    WHERE {' AND '.join(where)}
                    ORDER BY ma.sent_at ASC, ma.msg_id ASC
                    LIMIT %s
                    """,
                    tuple(params),
                )
                for r in cur.fetchall():
                    out.append(
                        {
                            "source_kind": "message",
                            "source_id": int(r[0]),
                            "platform": str(r[1] or "whatsapp"),
                            "chat_id": str(r[2] or ""),
                            "canonical_chat_id": str(r[3] or ""),
                            "chat_name": str(r[4] or r[2] or ""),
                            "is_group": bool(r[5]),
                            "owner_user_id": str(r[6] or "przemek"),
                            "speaker_id": str(r[7]) if r[7] else None,
                            "speaker_name": str(r[8] or "?"),
                            "text": str(r[9] or ""),
                            "scope": str(r[10] or "HOUSEHOLD"),
                            "occurred_at": r[11],
                            "l2_session_id": str(r[12]) if r[12] else None,
                            "l2_topic": str(r[13] or ""),
                            "l2_summary": str(r[14] or ""),
                            "existing_thread_key": str(r[15]) if r[15] else None,
                        }
                    )
        return out

    def upsert_sentiment_threads(
        self,
        threads: Sequence[Mapping[str, Any]],
        *,
        replace_channel: tuple[str, str, str] | None = None,
    ) -> int:
        """Persist conversation/thread-level sentiment summaries idempotently."""
        if not threads and replace_channel is None:
            return 0
        saved = 0
        kept_keys: list[str] = []
        with self._tx() as cur:
            for th in threads:
                tkey = str(th["thread_key"])
                kept_keys.append(tkey)
                st_at = th.get("started_at")
                if isinstance(st_at, str):
                    st_at = coerce_utc_datetime(st_at)
                if st_at is None:
                    st_at = dt.datetime.now(dt.timezone.utc)
                en_at = th.get("ended_at")
                if isinstance(en_at, str):
                    en_at = coerce_utc_datetime(en_at)
                if en_at is None:
                    en_at = st_at
                cur.execute(
                    """
                    INSERT INTO sentiment_threads (
                        thread_key, source_kind, category, platform, chat_id, canonical_chat_id,
                        chat_name, is_group, l2_session_id, scope, started_at, ended_at,
                        turn_count, message_count, participants, participant_ids,
                        score, label, confidence, opening_score, closing_score, arc,
                        emotions, topic, dialogue_preview, context_note,
                        first_source_id, last_source_id, analyzer, analyzed_at
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s, %s,
                        %s, %s, %s::jsonb, %s,
                        %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s, NOW()
                    )
                    ON CONFLICT (thread_key) DO UPDATE SET
                        category = EXCLUDED.category,
                        platform = EXCLUDED.platform,
                        chat_id = EXCLUDED.chat_id,
                        canonical_chat_id = EXCLUDED.canonical_chat_id,
                        chat_name = EXCLUDED.chat_name,
                        is_group = EXCLUDED.is_group,
                        l2_session_id = EXCLUDED.l2_session_id,
                        scope = EXCLUDED.scope,
                        started_at = EXCLUDED.started_at,
                        ended_at = EXCLUDED.ended_at,
                        turn_count = EXCLUDED.turn_count,
                        message_count = EXCLUDED.message_count,
                        participants = EXCLUDED.participants,
                        participant_ids = EXCLUDED.participant_ids,
                        score = CASE WHEN sentiment_threads.manual_override THEN sentiment_threads.score ELSE EXCLUDED.score END,
                        label = CASE WHEN sentiment_threads.manual_override THEN sentiment_threads.label ELSE EXCLUDED.label END,
                        confidence = CASE WHEN sentiment_threads.manual_override THEN sentiment_threads.confidence ELSE EXCLUDED.confidence END,
                        opening_score = EXCLUDED.opening_score,
                        closing_score = EXCLUDED.closing_score,
                        arc = CASE WHEN sentiment_threads.manual_override THEN sentiment_threads.arc ELSE EXCLUDED.arc END,
                        emotions = CASE WHEN sentiment_threads.manual_override THEN sentiment_threads.emotions ELSE EXCLUDED.emotions END,
                        topic = EXCLUDED.topic,
                        dialogue_preview = EXCLUDED.dialogue_preview,
                        context_note = EXCLUDED.context_note,
                        first_source_id = EXCLUDED.first_source_id,
                        last_source_id = EXCLUDED.last_source_id,
                        analyzer = CASE WHEN sentiment_threads.manual_override THEN sentiment_threads.analyzer ELSE EXCLUDED.analyzer END,
                        analyzed_at = NOW()
                    """,
                    (
                        tkey,
                        str(th["source_kind"]),
                        str(th["category"]),
                        str(th.get("platform") or "voice"),
                        str(th.get("chat_id") or ""),
                        str(th.get("canonical_chat_id") or th.get("chat_id") or ""),
                        str(th.get("chat_name") or ""),
                        bool(th.get("is_group", False)),
                        th.get("l2_session_id") or None,
                        str(th.get("scope") or "HOUSEHOLD"),
                        st_at,
                        en_at,
                        int(th.get("turn_count") or 1),
                        int(th.get("message_count") or 1),
                        json.dumps(list(th.get("participants") or []), ensure_ascii=False),
                        list(th.get("participant_ids") or []),
                        float(th["score"]),
                        str(th["label"]),
                        float(th.get("confidence", 0.70)),
                        float(th.get("opening_score", th["score"])),
                        float(th.get("closing_score", th["score"])),
                        str(th.get("arc") or "steady_neutral"),
                        list(th.get("emotions") or []),
                        str(th.get("topic") or "")[:180],
                        str(th.get("dialogue_preview") or "")[:900],
                        str(th.get("context_note") or "")[:260],
                        int(th.get("first_source_id") or 0),
                        int(th.get("last_source_id") or 0),
                        str(th.get("analyzer") or "e5+lexicon+thread"),
                    ),
                )
                saved += 1
            if replace_channel is not None:
                r_kind, r_plat, r_canon = replace_channel
                if kept_keys:
                    cur.execute(
                        """
                        DELETE FROM sentiment_threads
                        WHERE source_kind = %s AND platform = %s AND canonical_chat_id = %s
                          AND NOT manual_override
                          AND NOT (thread_key = ANY(%s))
                        """,
                        (str(r_kind), str(r_plat), str(r_canon), kept_keys),
                    )
                else:
                    cur.execute(
                        """
                        DELETE FROM sentiment_threads
                        WHERE source_kind = %s AND platform = %s AND canonical_chat_id = %s
                          AND NOT manual_override
                        """,
                        (str(r_kind), str(r_plat), str(r_canon)),
                    )
        return saved

    def prune_sentiment_channel_threads(
        self,
        source_kind: str,
        platform: str,
        canonical_chat_id: str,
        kept_keys: Sequence[str],
    ) -> int:
        """Delete obsolete non-manual thread splits for ONE channel after a full untruncated recompute."""
        keys = [str(k).strip() for k in (kept_keys or []) if str(k).strip()]
        with self._tx() as cur:
            if keys:
                cur.execute(
                    """
                    DELETE FROM sentiment_threads
                    WHERE source_kind = %s AND platform = %s AND canonical_chat_id = %s
                      AND NOT manual_override
                      AND NOT (thread_key = ANY(%s))
                    """,
                    (str(source_kind), str(platform), str(canonical_chat_id), keys),
                )
            else:
                cur.execute(
                    """
                    DELETE FROM sentiment_threads
                    WHERE source_kind = %s AND platform = %s AND canonical_chat_id = %s
                      AND NOT manual_override
                    """,
                    (str(source_kind), str(platform), str(canonical_chat_id)),
                )
            return int(cur.rowcount or 0)

    def fetch_sentiment_thread_turns(
        self,
        thread_key: str,
        *,
        include_vaults: bool = False,
    ) -> dict[str, Any] | None:
        """Return one scored thread plus every turn inside it (showing contextual vs standalone score)."""
        tkey = (thread_key or "").strip()
        if not tkey:
            return None
        scope_th = "TRUE" if include_vaults else "st.scope NOT LIKE 'PRIVATE:%%'"
        scope_sr = "TRUE" if include_vaults else "sr.scope NOT LIKE 'PRIVATE:%%'"
        with self._tx() as cur:
            cur.execute(
                f"""
                SELECT st.thread_id, st.thread_key, st.source_kind, st.category, st.platform,
                       st.chat_id, st.canonical_chat_id, st.chat_name, st.is_group, st.l2_session_id,
                       st.scope, st.started_at, st.ended_at, st.turn_count, st.message_count,
                       st.participants, st.score, st.label, st.confidence,
                       st.opening_score, st.closing_score, st.arc, st.emotions,
                       st.topic, st.dialogue_preview, st.context_note, st.analyzer,
                       st.manual_override, st.manual_note, st.manual_updated_at
                FROM sentiment_threads st
                WHERE st.thread_key = %s AND {scope_th}
                LIMIT 1
                """,
                (tkey,),
            )
            tr = cur.fetchone()
            if not tr:
                return None
            thread = {
                "thread_id": int(tr[0]),
                "thread_key": str(tr[1]),
                "source_kind": str(tr[2]),
                "category": str(tr[3]),
                "platform": str(tr[4]),
                "chat_id": str(tr[5] or ""),
                "canonical_chat_id": str(tr[6] or ""),
                "chat_name": str(tr[7] or ""),
                "is_group": bool(tr[8]),
                "l2_session_id": str(tr[9]) if tr[9] else None,
                "scope": str(tr[10] or "HOUSEHOLD"),
                "started_at": tr[11].isoformat() if tr[11] else None,
                "ended_at": tr[12].isoformat() if tr[12] else None,
                "turn_count": int(tr[13] or 1),
                "message_count": int(tr[14] or 1),
                "participants": list(tr[15] or []),
                "score": round(float(tr[16] or 0.0), 3),
                "label": str(tr[17]),
                "confidence": round(float(tr[18] or 0.0), 2),
                "opening_score": round(float(tr[19] or 0.0), 3),
                "closing_score": round(float(tr[20] or 0.0), 3),
                "arc": str(tr[21] or "steady_neutral"),
                "emotions": list(tr[22] or []),
                "topic": str(tr[23] or ""),
                "dialogue_preview": str(tr[24] or ""),
                "context_note": str(tr[25] or ""),
                "analyzer": str(tr[26] or "e5+lexicon+thread"),
                "manual_override": bool(tr[27]),
                "manual_note": str(tr[28] or ""),
                "manual_updated_at": tr[29].isoformat() if tr[29] else None,
            }
            cur.execute(
                f"""
                SELECT sr.sentiment_id, sr.source_kind, sr.source_id, sr.speaker_id, sr.speaker_name,
                       sr.occurred_at, sr.score, sr.raw_score, sr.context_adjusted,
                       sr.label, sr.confidence, sr.emotions, sr.excerpt, sr.analyzer,
                       sr.manual_override, sr.manual_note, sr.manual_updated_at
                FROM sentiment_records sr
                WHERE sr.thread_key = %s AND {scope_sr}
                ORDER BY sr.occurred_at ASC, sr.source_id ASC
                LIMIT 200
                """,
                (tkey,),
            )
            turns = [
                {
                    "sentiment_id": int(r[0]),
                    "source_kind": str(r[1]),
                    "source_id": int(r[2]),
                    "speaker_id": str(r[3]) if r[3] else None,
                    "speaker_name": str(r[4] or "?"),
                    "occurred_at": r[5].isoformat() if r[5] else None,
                    "score": round(float(r[6] or 0.0), 3),
                    "raw_score": round(float(r[7]), 3) if r[7] is not None else None,
                    "context_adjusted": bool(r[8]),
                    "label": str(r[9]),
                    "confidence": round(float(r[10] or 0.0), 2),
                    "emotions": list(r[11] or []),
                    "excerpt": str(r[12] or ""),
                    "analyzer": str(r[13] or "e5+lexicon+thread"),
                    "manual_override": bool(r[14]),
                    "manual_note": str(r[15] or ""),
                    "manual_updated_at": r[16].isoformat() if r[16] else None,
                }
                for r in cur.fetchall()
            ]
        return {"thread": thread, "turns": turns}

    def fetch_sentiment_thread_source_items(
        self,
        thread_key: str,
        *,
        include_vaults: bool = True,
    ) -> list[dict[str, Any]]:
        """Fetch raw source rows for ONE specific `thread_key` so resetting an override re-scores only that thread (<0.5s)."""
        tkey = (thread_key or "").strip()
        if not tkey:
            return []
        out: list[dict[str, Any]] = []
        with self._tx() as cur:
            cur.execute("SELECT source_kind FROM sentiment_threads WHERE thread_key = %s LIMIT 1", (tkey,))
            row = cur.fetchone()
            if not row:
                return []
            sk = str(row[0])
            if sk == "l1":
                scope_sql = "TRUE" if include_vaults else "u.scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(u.flags))"
                cur.execute(
                    f"""
                    SELECT u.utterance_id,
                           COALESCE(NULLIF(BTRIM(u.zone), ''), 'salon') AS zone_k,
                           u.speaker,
                           COALESCE(p.display_name, u.speaker) AS speaker_name,
                           COALESCE(NULLIF(BTRIM(u.text_refined), ''), u.text) AS eff_text,
                           u.scope,
                           u.ts,
                           u.session_id,
                           l2.active_topic,
                           l2.rolling_summary,
                           sr.thread_key
                    FROM sentiment_records sr
                    JOIN memory_l1 u ON sr.source_kind = 'l1' AND sr.source_id = u.utterance_id
                    LEFT JOIN persons p ON LOWER(p.person_id) = LOWER(u.speaker)
                    LEFT JOIN memory_l2 l2 ON l2.session_id = u.session_id
                    WHERE sr.thread_key = %s AND {scope_sql}
                    ORDER BY u.ts ASC, u.utterance_id ASC
                    LIMIT 200
                    """,
                    (tkey,),
                )
                for r in cur.fetchall():
                    out.append(
                        {
                            "source_kind": "l1",
                            "source_id": int(r[0]),
                            "platform": "voice",
                            "chat_id": str(r[1] or "salon"),
                            "canonical_chat_id": f"voice:{r[1] or 'salon'}",
                            "chat_name": f"Dom: {r[1] or 'salon'}",
                            "is_group": False,
                            "owner_user_id": str(r[2] or "przemek"),
                            "speaker_id": str(r[2] or "unknown"),
                            "speaker_name": str(r[3] or r[2] or "?"),
                            "text": str(r[4] or ""),
                            "scope": str(r[5] or "HOUSEHOLD"),
                            "occurred_at": r[6],
                            "l2_session_id": str(r[7]) if r[7] else None,
                            "l2_topic": str(r[8] or ""),
                            "l2_summary": str(r[9] or ""),
                            "existing_thread_key": str(r[10]) if r[10] else tkey,
                        }
                    )
            else:
                scope_sql = "TRUE" if include_vaults else "ma.scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(ma.flags))"
                cur.execute(
                    f"""
                    SELECT ma.msg_id,
                           ma.platform,
                           ma.chat_id,
                           COALESCE(NULLIF(BTRIM(ma.canonical_chat_id), ''), ma.chat_id) AS canon_id,
                           ma.chat_name,
                           ma.is_group,
                           ma.owner_user_id,
                           ma.sender_person_id,
                           COALESCE(p.display_name, ma.sender_name, ma.sender_person_id, '?') AS sender_disp,
                           ma.content,
                           ma.scope,
                           ma.sent_at,
                           ma.l2_session_id,
                           l2.active_topic,
                           l2.rolling_summary,
                           sr.thread_key
                    FROM sentiment_records sr
                    JOIN messages_archive ma ON sr.source_kind = 'message' AND sr.source_id = ma.msg_id
                    LEFT JOIN persons p ON LOWER(p.person_id) = LOWER(ma.sender_person_id)
                    LEFT JOIN memory_l2 l2 ON l2.session_id = ma.l2_session_id
                    WHERE sr.thread_key = %s AND {scope_sql}
                    ORDER BY ma.sent_at ASC, ma.msg_id ASC
                    LIMIT 200
                    """,
                    (tkey,),
                )
                for r in cur.fetchall():
                    out.append(
                        {
                            "source_kind": "message",
                            "source_id": int(r[0]),
                            "platform": str(r[1] or "whatsapp"),
                            "chat_id": str(r[2] or ""),
                            "canonical_chat_id": str(r[3] or ""),
                            "chat_name": str(r[4] or r[2] or ""),
                            "is_group": bool(r[5]),
                            "owner_user_id": str(r[6] or "przemek"),
                            "speaker_id": str(r[7]) if r[7] else None,
                            "speaker_name": str(r[8] or "?"),
                            "text": str(r[9] or ""),
                            "scope": str(r[10] or "HOUSEHOLD"),
                            "occurred_at": r[11],
                            "l2_session_id": str(r[12]) if r[12] else None,
                            "l2_topic": str(r[13] or ""),
                            "l2_summary": str(r[14] or ""),
                            "existing_thread_key": str(r[15]) if r[15] else tkey,
                        }
                    )
        return out

    def fetch_sentiment_candidates(
        self,
        *,
        limit: int = 80,
        days: int | None = None,
        force_recompute: bool = False,
        include_vaults: bool = True,
        after_cursor: tuple[str, int] | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch unscored (or all when `force_recompute=True`) L1 utterances and chat messages for sentiment scoring."""
        lim = max(1, min(int(limit), 250))
        cutoff: dt.datetime | None = (
            dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=int(days))
            if (days is not None and int(days) > 0)
            else None
        )
        out: list[dict[str, Any]] = []
        cur_kind, cur_id = after_cursor if after_cursor else ("", 0)

        with self._tx() as cur:
            # 1. Home voice utterances (`memory_l1`)
            if cur_kind in ("", "l1") and len(out) < lim:
                l1_where = ["COALESCE(NULLIF(BTRIM(u.text_refined), ''), BTRIM(u.text)) <> ''"]
                l1_params: list[Any] = []
                if not include_vaults:
                    l1_where.append("u.scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(u.flags))")
                if cutoff is not None:
                    l1_where.append("u.ts >= %s")
                    l1_params.append(cutoff)
                if cur_kind == "l1":
                    l1_where.append("u.utterance_id > %s")
                    l1_params.append(int(cur_id))
                if not force_recompute:
                    l1_where.append(
                        "NOT EXISTS (SELECT 1 FROM sentiment_records sr WHERE sr.source_kind = 'l1' AND sr.source_id = u.utterance_id)"
                    )
                l1_params.append(lim - len(out))
                cur.execute(
                    f"""
                    SELECT u.utterance_id,
                           u.zone,
                           u.speaker,
                           COALESCE(p.display_name, u.speaker) AS speaker_name,
                           COALESCE(NULLIF(BTRIM(u.text_refined), ''), u.text) AS eff_text,
                           u.scope,
                           u.ts
                    FROM memory_l1 u
                    LEFT JOIN persons p ON LOWER(p.person_id) = LOWER(u.speaker)
                    WHERE {' AND '.join(l1_where)}
                    ORDER BY u.utterance_id ASC
                    LIMIT %s
                    """,
                    tuple(l1_params),
                )
                for r in cur.fetchall():
                    out.append(
                        {
                            "source_kind": "l1",
                            "source_id": int(r[0]),
                            "platform": "voice",
                            "chat_id": str(r[1] or "salon"),
                            "canonical_chat_id": f"voice:{r[1] or 'salon'}",
                            "chat_name": f"Dom: {r[1] or 'salon'}",
                            "is_group": False,
                            "owner_user_id": str(r[2] or "przemek"),
                            "speaker_id": str(r[2] or "unknown"),
                            "speaker_name": str(r[3] or r[2] or "?"),
                            "text": str(r[4] or ""),
                            "scope": str(r[5] or "HOUSEHOLD"),
                            "occurred_at": r[6],
                        }
                    )

            # 2. Archived chat messages (`messages_archive`)
            if len(out) < lim:
                ma_where = ["BTRIM(ma.content) <> ''"]
                ma_params: list[Any] = []
                if not include_vaults:
                    ma_where.append("ma.scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(ma.flags))")
                if cutoff is not None:
                    ma_where.append("ma.sent_at >= %s")
                    ma_params.append(cutoff)
                if cur_kind == "message":
                    ma_where.append("ma.msg_id > %s")
                    ma_params.append(int(cur_id))
                if not force_recompute:
                    ma_where.append(
                        "NOT EXISTS (SELECT 1 FROM sentiment_records sr WHERE sr.source_kind = 'message' AND sr.source_id = ma.msg_id)"
                    )
                ma_params.append(lim - len(out))
                cur.execute(
                    f"""
                    SELECT ma.msg_id,
                           ma.platform,
                           ma.chat_id,
                           COALESCE(ma.canonical_chat_id, ma.chat_id) AS canon_id,
                           ma.chat_name,
                           ma.is_group,
                           ma.owner_user_id,
                           ma.sender_person_id,
                           COALESCE(p.display_name, ma.sender_name, ma.sender_person_id, '?') AS sender_disp,
                           ma.content,
                           ma.scope,
                           ma.sent_at
                    FROM messages_archive ma
                    LEFT JOIN persons p ON LOWER(p.person_id) = LOWER(ma.sender_person_id)
                    WHERE {' AND '.join(ma_where)}
                    ORDER BY ma.msg_id ASC
                    LIMIT %s
                    """,
                    tuple(ma_params),
                )
                for r in cur.fetchall():
                    out.append(
                        {
                            "source_kind": "message",
                            "source_id": int(r[0]),
                            "platform": str(r[1] or "whatsapp"),
                            "chat_id": str(r[2] or ""),
                            "canonical_chat_id": str(r[3] or ""),
                            "chat_name": str(r[4] or r[2] or ""),
                            "is_group": bool(r[5]),
                            "owner_user_id": str(r[6] or "przemek"),
                            "speaker_id": str(r[7]) if r[7] else None,
                            "speaker_name": str(r[8] or "?"),
                            "text": str(r[9] or ""),
                            "scope": str(r[10] or "HOUSEHOLD"),
                            "occurred_at": r[11],
                        }
                    )
        return out

    def upsert_sentiment_records(self, records: Sequence[Mapping[str, Any]]) -> int:
        """Persist scored sentiment rows idempotently (`ON CONFLICT (source_kind, source_id) DO UPDATE`)."""
        if not records:
            return 0
        saved = 0
        with self._tx() as cur:
            for rec in records:
                occ = rec.get("occurred_at")
                if isinstance(occ, str):
                    occ = coerce_utc_datetime(occ)
                if occ is None:
                    occ = dt.datetime.now(dt.timezone.utc)
                raw_sc = rec.get("raw_score")
                raw_sc_val = float(raw_sc) if raw_sc is not None else float(rec["score"])
                cur.execute(
                    """
                    INSERT INTO sentiment_records (
                        source_kind, source_id, thread_key, category, platform, chat_id, chat_name,
                        is_group, speaker_id, speaker_name, scope, occurred_at,
                        score, raw_score, context_adjusted, label, confidence, emotions, excerpt, analyzer, analyzed_at
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s, %s, %s, %s, NOW()
                    )
                    ON CONFLICT (source_kind, source_id) DO UPDATE SET
                        thread_key = EXCLUDED.thread_key,
                        category = EXCLUDED.category,
                        platform = EXCLUDED.platform,
                        chat_id = EXCLUDED.chat_id,
                        chat_name = EXCLUDED.chat_name,
                        is_group = EXCLUDED.is_group,
                        speaker_id = EXCLUDED.speaker_id,
                        speaker_name = EXCLUDED.speaker_name,
                        scope = EXCLUDED.scope,
                        occurred_at = EXCLUDED.occurred_at,
                        score = CASE WHEN sentiment_records.manual_override THEN sentiment_records.score ELSE EXCLUDED.score END,
                        raw_score = EXCLUDED.raw_score,
                        context_adjusted = CASE WHEN sentiment_records.manual_override THEN sentiment_records.context_adjusted ELSE EXCLUDED.context_adjusted END,
                        label = CASE WHEN sentiment_records.manual_override THEN sentiment_records.label ELSE EXCLUDED.label END,
                        confidence = CASE WHEN sentiment_records.manual_override THEN sentiment_records.confidence ELSE EXCLUDED.confidence END,
                        emotions = CASE WHEN sentiment_records.manual_override THEN sentiment_records.emotions ELSE EXCLUDED.emotions END,
                        excerpt = EXCLUDED.excerpt,
                        analyzer = CASE WHEN sentiment_records.manual_override THEN sentiment_records.analyzer ELSE EXCLUDED.analyzer END,
                        analyzed_at = NOW()
                    """,
                    (
                        str(rec["source_kind"]),
                        int(rec["source_id"]),
                        str(rec["thread_key"]) if rec.get("thread_key") else None,
                        str(rec["category"]),
                        str(rec.get("platform") or "voice"),
                        str(rec.get("chat_id") or ""),
                        str(rec.get("chat_name") or ""),
                        bool(rec.get("is_group", False)),
                        rec.get("speaker_id"),
                        str(rec.get("speaker_name") or "?"),
                        str(rec.get("scope") or "HOUSEHOLD"),
                        occ,
                        float(rec["score"]),
                        raw_sc_val,
                        bool(rec.get("context_adjusted", False)),
                        str(rec["label"]),
                        float(rec.get("confidence", 0.65)),
                        list(rec.get("emotions") or []),
                        str(rec.get("excerpt") or "")[:220],
                        str(rec.get("analyzer") or "e5+lexicon+thread"),
                    ),
                )
                saved += 1
        return saved

    @staticmethod
    def _parse_sentiment_time_bounds(
        days: int | None,
        date_from: str = "",
        date_to: str = "",
    ) -> tuple[dt.datetime | None, dt.datetime | None, dt.datetime | None]:
        """Return `(start_utc, end_utc, prev_start_utc)` supporting either explicit `date_from`/`date_to` or `days`."""
        from zoneinfo import ZoneInfo  # noqa: PLC0415

        tz_pl = ZoneInfo("Europe/Warsaw")
        now_utc = dt.datetime.now(dt.timezone.utc)
        df = (date_from or "").strip()
        dt_s = (date_to or "").strip()

        def _parse_bound(raw: str, end_of_day: bool) -> dt.datetime | None:
            if not raw:
                return None
            try:
                if len(raw) == 10 and raw[4] == "-" and raw[7] == "-":
                    d_only = dt.date.fromisoformat(raw)
                    t_part = dt.time(23, 59, 59, 999999) if end_of_day else dt.time(0, 0, 0)
                    return dt.datetime.combine(d_only, t_part, tzinfo=tz_pl).astimezone(dt.timezone.utc)
                parsed = coerce_utc_datetime(raw)
                return parsed
            except Exception:
                return None

        start_dt = _parse_bound(df, False)
        end_dt = _parse_bound(dt_s, True)
        if start_dt is not None or end_dt is not None:
            prev_start: dt.datetime | None = None
            if start_dt is not None:
                eff_end = end_dt or now_utc
                span = eff_end - start_dt
                if span.total_seconds() >= 3600:
                    prev_start = start_dt - span
            return start_dt, end_dt, prev_start

        d_int = max(0, min(int(days if days is not None else 30), 3650))
        if d_int > 0:
            cutoff = now_utc - dt.timedelta(days=d_int)
            return cutoff, None, now_utc - dt.timedelta(days=d_int * 2)
        return None, None, None

    @staticmethod
    def _sentiment_order_sql(view_mode: str, sort: str) -> str:
        s = (sort or "date_desc").strip().lower()
        if view_mode == "threads":
            mapping = {
                "date_desc": "st.ended_at DESC, st.thread_id DESC",
                "date_asc": "st.ended_at ASC, st.thread_id ASC",
                "score_asc": "st.score ASC, st.ended_at DESC",
                "score_desc": "st.score DESC, st.ended_at DESC",
                "msgs_desc": "st.message_count DESC, st.ended_at DESC",
                "msgs_asc": "st.message_count ASC, st.ended_at DESC",
                "platform_asc": "LOWER(COALESCE(st.platform, '')) ASC, LOWER(COALESCE(st.chat_name, '')) ASC, st.ended_at DESC",
                "platform_desc": "LOWER(COALESCE(st.platform, '')) DESC, LOWER(COALESCE(st.chat_name, '')) DESC, st.ended_at DESC",
                "speaker_asc": "LOWER(COALESCE(st.participants::text, '')) ASC, st.ended_at DESC",
                "speaker_desc": "LOWER(COALESCE(st.participants::text, '')) DESC, st.ended_at DESC",
                "topic_asc": "LOWER(COALESCE(st.topic, st.dialogue_preview, '')) ASC, st.ended_at DESC",
                "topic_desc": "LOWER(COALESCE(st.topic, st.dialogue_preview, '')) DESC, st.ended_at DESC",
            }
            return mapping.get(s, mapping["date_desc"])
        mapping_sr = {
            "date_desc": "sr.occurred_at DESC, sr.sentiment_id DESC",
            "date_asc": "sr.occurred_at ASC, sr.sentiment_id ASC",
            "score_asc": "sr.score ASC, sr.occurred_at DESC",
            "score_desc": "sr.score DESC, sr.occurred_at DESC",
            "msgs_desc": "sr.occurred_at DESC, sr.sentiment_id DESC",
            "platform_asc": "LOWER(COALESCE(sr.platform, '')) ASC, LOWER(COALESCE(sr.chat_name, '')) ASC, sr.occurred_at DESC",
            "platform_desc": "LOWER(COALESCE(sr.platform, '')) DESC, LOWER(COALESCE(sr.chat_name, '')) DESC, sr.occurred_at DESC",
            "speaker_asc": "LOWER(COALESCE(sr.speaker_name, '')) ASC, sr.occurred_at DESC",
            "speaker_desc": "LOWER(COALESCE(sr.speaker_name, '')) DESC, sr.occurred_at DESC",
            "topic_asc": "LOWER(COALESCE(sr.excerpt, '')) ASC, sr.occurred_at DESC",
            "topic_desc": "LOWER(COALESCE(sr.excerpt, '')) DESC, sr.occurred_at DESC",
        }
        return mapping_sr.get(s, mapping_sr["date_desc"])

    def query_sentiment_quick_summary(self, *, days: int = 7, include_vaults: bool = False) -> dict[str, Any]:
        """Ultra-fast 2-query sentiment summary for Homepage & interactive mood answers (~3 ms vs ~200 ms)."""
        d_int = max(1, int(days or 7))
        scope_st = "TRUE" if include_vaults else "st.scope = 'HOUSEHOLD'"
        with self._tx() as cur:
            cur.execute(
                f"""
                SELECT COUNT(*), COALESCE(AVG(st.score), 0),
                       COUNT(*) FILTER (WHERE st.label = 'positive'),
                       COUNT(*) FILTER (WHERE st.label = 'neutral'),
                       COUNT(*) FILTER (WHERE st.label = 'negative'),
                       COALESCE(SUM(st.message_count), 0)
                FROM sentiment_threads st
                WHERE {scope_st} AND st.ended_at >= NOW() - (%s || ' days')::interval
                """,
                (d_int,),
            )
            r = cur.fetchone() or (0, 0.0, 0, 0, 0, 0)
            cur.execute(
                f"""
                SELECT COALESCE(AVG(st.score), 0), COUNT(*)
                FROM sentiment_threads st
                WHERE {scope_st}
                  AND st.ended_at >= NOW() - (%s || ' days')::interval
                  AND st.ended_at < NOW() - (%s || ' days')::interval
                """,
                (d_int * 2, d_int),
            )
            pr = cur.fetchone() or (0.0, 0)
        tot = int(r[0] or 0)
        avg_s = round(float(r[1] or 0.0), 3)
        pos_c = int(r[2] or 0)
        neu_c = int(r[3] or 0)
        neg_c = int(r[4] or 0)
        msgs_c = int(r[5] or 0)
        prev_cnt = int(pr[1] or 0)
        prev_avg = round(float(pr[0] or 0.0), 3) if prev_cnt else None
        trend_delta = round(avg_s - prev_avg, 3) if (tot and prev_avg is not None) else None
        if tot == 0:
            tone = "brak danych"
        elif avg_s >= 0.20:
            tone = "ciepła i wspierająca"
        elif avg_s <= -0.15:
            tone = "napięta — warto porozmawiać spokojnie"
        else:
            tone = "spokojna i zrównoważona"
        return {
            "days": d_int,
            "threads_total": tot,
            "messages_total": msgs_c,
            "avg_score": avg_s,
            "trend_delta": trend_delta,
            "positive_cnt": pos_c,
            "neutral_cnt": neu_c,
            "negative_cnt": neg_c,
            "positive_pct": round(100.0 * pos_c / tot, 1) if tot else 0.0,
            "negative_pct": round(100.0 * neg_c / tot, 1) if tot else 0.0,
            "overall_tone": tone,
        }

    def query_sentiment_overview(
        self,
        *,
        category: str = "all",
        days: int = 30,
        date_from: str = "",
        date_to: str = "",
        platform: str = "",
        chat_id: str = "",
        zone: str = "",
        speaker: str = "",
        label: str = "",
        arc: str = "",
        override_filter: str = "",
        sort: str = "date_desc",
        q: str = "",
        view: str = "threads",
        include_vaults: bool = False,
        limit: int = 60,
        include_both_views: bool = True,
        include_samples: bool = True,
        include_meta: bool = True,
        include_rows: bool = True,
    ) -> dict[str, Any]:
        """Compute conversation/thread-first sentiment analytics, trend series, breakdowns, and drilldowns."""
        cat = (category or "all").strip().lower()
        if cat not in ("all", "residents_dm", "home_voice", "group_chats", "other_dm"):
            cat = "all"
        view_mode = (view or "threads").strip().lower()
        if view_mode not in ("threads", "messages"):
            view_mode = "threads"
        d_int = max(0, min(int(days if days is not None else 30), 3650))
        df_s = (date_from or "").strip()
        dt_s = (date_to or "").strip()
        plat_f = (platform or "").strip().lower()
        cid_f = (chat_id or "").strip()
        zone_f = (zone or "").strip().lower()
        sp_f = (speaker or "").strip().lower()
        lbl_f = (label or "").strip().lower()
        arc_f = (arc or "").strip().lower()
        ov_f = (override_filter or "").strip().lower()
        sort_f = (sort or "date_desc").strip().lower()
        q_f = (q or "").strip()
        lim = max(10, min(int(limit), 200))

        cutoff, end_cutoff, prev_start = self._parse_sentiment_time_bounds(d_int, df_s, dt_s)

        scope_sr = "TRUE" if include_vaults else "sr.scope NOT LIKE 'PRIVATE:%%'"
        scope_st = "TRUE" if include_vaults else "st.scope NOT LIKE 'PRIVATE:%%'"
        l1_scope_sql = "TRUE" if include_vaults else "scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(flags))"
        ma_scope_sql = "TRUE" if include_vaults else "scope NOT LIKE 'PRIVATE:%%' AND NOT ('SECRET' = ANY(flags))"

        def _split_f(raw: str, *, lower: bool = False) -> list[str]:
            s = (raw or "").strip()
            if not s or s.lower() == "all":
                return []
            res: list[str] = []
            for p in s.split(","):
                v = p.strip()
                if not v or v.lower() == "all":
                    continue
                if lower:
                    v = v.lower()
                if v not in res:
                    res.append(v)
            return res

        plat_vals = _split_f(plat_f, lower=True)
        cid_vals = _split_f(cid_f)
        zone_vals = _split_f(zone_f, lower=True)
        sp_vals = _split_f(sp_f, lower=True)
        lbl_vals = [x for x in _split_f(lbl_f, lower=True) if x in ("positive", "neutral", "negative")]
        arc_vals = _split_f(arc_f, lower=True)
        ov_vals = _split_f(ov_f, lower=True)

        def _build_sr_where(
            *, include_time: bool = True, include_category: bool = True, include_label: bool = True
        ) -> tuple[str, list[Any]]:
            clauses = [scope_sr]
            params: list[Any] = []
            if include_time and cutoff is not None:
                clauses.append("sr.occurred_at >= %s")
                params.append(cutoff)
            if include_time and end_cutoff is not None:
                clauses.append("sr.occurred_at <= %s")
                params.append(end_cutoff)
            if include_category and cat != "all":
                clauses.append("sr.category = %s")
                params.append(cat)
            if plat_vals:
                clauses.append("sr.platform = ANY(%s)")
                params.append(plat_vals)
            if cid_vals:
                clauses.append("sr.chat_id = ANY(%s)")
                params.append(cid_vals)
            if zone_vals:
                clauses.append("sr.source_kind = 'l1' AND LOWER(sr.chat_id) = ANY(%s)")
                params.append(zone_vals)
            if sp_vals:
                sp_or = ["LOWER(COALESCE(sr.speaker_id, '')) = ANY(%s)"]
                params.append(sp_vals)
                for sv in sp_vals:
                    sp_or.append("LOWER(sr.speaker_name) LIKE %s")
                    params.append(f"%{sv}%")
                clauses.append("(" + " OR ".join(sp_or) + ")")
            if include_label and lbl_vals:
                clauses.append("sr.label = ANY(%s)")
                params.append(lbl_vals)
            if ov_vals:
                ov_or: list[str] = []
                if "manual" in ov_vals:
                    ov_or.append("sr.manual_override = TRUE")
                if "context_adjusted" in ov_vals:
                    ov_or.append("sr.context_adjusted = TRUE")
                if "auto" in ov_vals:
                    ov_or.append("sr.manual_override = FALSE")
                if ov_or:
                    clauses.append("(" + " OR ".join(ov_or) + ")")
            if q_f:
                clauses.append(
                    "(sr.excerpt ILIKE %s OR sr.chat_name ILIKE %s OR sr.speaker_name ILIKE %s OR sr.manual_note ILIKE %s)"
                )
                pat = f"%{q_f}%"
                params.extend([pat, pat, pat, pat])
            return " AND ".join(clauses), params

        def _build_st_where(
            *, include_time: bool = True, include_category: bool = True, include_label: bool = True
        ) -> tuple[str, list[Any]]:
            clauses = [scope_st]
            params: list[Any] = []
            if include_time and cutoff is not None:
                clauses.append("st.ended_at >= %s")
                params.append(cutoff)
            if include_time and end_cutoff is not None:
                clauses.append("st.ended_at <= %s")
                params.append(end_cutoff)
            if include_category and cat != "all":
                clauses.append("st.category = %s")
                params.append(cat)
            if plat_vals:
                clauses.append("st.platform = ANY(%s)")
                params.append(plat_vals)
            if cid_vals:
                clauses.append("st.chat_id = ANY(%s)")
                params.append(cid_vals)
            if zone_vals:
                clauses.append("st.source_kind = 'l1' AND LOWER(st.chat_id) = ANY(%s)")
                params.append(zone_vals)
            if sp_vals:
                sp_or = ["st.participant_ids && %s::text[]"]
                params.append(sp_vals)
                for sv in sp_vals:
                    sp_or.append("LOWER(st.participants::text) LIKE %s")
                    params.append(f"%{sv}%")
                clauses.append("(" + " OR ".join(sp_or) + ")")
            if include_label and lbl_vals:
                clauses.append("st.label = ANY(%s)")
                params.append(lbl_vals)
            if arc_vals:
                clauses.append("st.arc = ANY(%s)")
                params.append(arc_vals)
            if ov_vals:
                ov_or = []
                if "manual" in ov_vals:
                    ov_or.append(
                        "(st.manual_override = TRUE OR EXISTS (SELECT 1 FROM sentiment_records sr_m WHERE sr_m.thread_key = st.thread_key AND sr_m.manual_override = TRUE))"
                    )
                if "context_adjusted" in ov_vals:
                    ov_or.append(
                        "EXISTS (SELECT 1 FROM sentiment_records sr_c WHERE sr_c.thread_key = st.thread_key AND sr_c.context_adjusted = TRUE)"
                    )
                if "auto" in ov_vals:
                    ov_or.append("st.manual_override = FALSE")
                if ov_or:
                    clauses.append("(" + " OR ".join(ov_or) + ")")
            if q_f:
                clauses.append(
                    "(st.topic ILIKE %s OR st.dialogue_preview ILIKE %s OR st.chat_name ILIKE %s "
                    "OR st.context_note ILIKE %s OR st.manual_note ILIKE %s "
                    "OR EXISTS (SELECT 1 FROM sentiment_records sr_q WHERE sr_q.thread_key = st.thread_key AND (sr_q.excerpt ILIKE %s OR sr_q.speaker_name ILIKE %s)))"
                )
                pat = f"%{q_f}%"
                params.extend([pat, pat, pat, pat, pat, pat, pat])
            return " AND ".join(clauses), params

        def _row_to_thread(r: Any) -> dict[str, Any]:
            return {
                "thread_id": int(r[0]),
                "thread_key": str(r[1]),
                "source_kind": str(r[2]),
                "category": str(r[3]),
                "platform": str(r[4]),
                "chat_id": str(r[5] or ""),
                "canonical_chat_id": str(r[6] or ""),
                "chat_name": str(r[7] or ""),
                "is_group": bool(r[8]),
                "l2_session_id": str(r[9]) if r[9] else None,
                "scope": str(r[10] or "HOUSEHOLD"),
                "started_at": r[11].isoformat() if r[11] else None,
                "ended_at": r[12].isoformat() if r[12] else None,
                "turn_count": int(r[13] or 1),
                "message_count": int(r[14] or 1),
                "participants": list(r[15] or []),
                "score": round(float(r[16] or 0.0), 3),
                "label": str(r[17]),
                "confidence": round(float(r[18] or 0.0), 2),
                "opening_score": round(float(r[19] or 0.0), 3),
                "closing_score": round(float(r[20] or 0.0), 3),
                "arc": str(r[21] or "steady_neutral"),
                "emotions": list(r[22] or []),
                "topic": str(r[23] or ""),
                "dialogue_preview": str(r[24] or ""),
                "context_note": str(r[25] or ""),
                "analyzer": str(r[26] or "e5+lexicon+thread"),
                "manual_override": bool(r[27]),
                "manual_note": str(r[28] or ""),
                "manual_updated_at": r[29].isoformat() if r[29] else None,
            }

        def _row_to_item(r: Any) -> dict[str, Any]:
            return {
                "sentiment_id": int(r[0]),
                "source_kind": str(r[1]),
                "source_id": int(r[2]),
                "thread_key": str(r[3]) if r[3] else None,
                "category": str(r[4]),
                "platform": str(r[5]),
                "chat_id": str(r[6] or ""),
                "chat_name": str(r[7] or ""),
                "is_group": bool(r[8]),
                "speaker_id": str(r[9]) if r[9] else None,
                "speaker_name": str(r[10] or "?"),
                "scope": str(r[11] or "HOUSEHOLD"),
                "occurred_at": r[12].isoformat() if r[12] else None,
                "score": round(float(r[13] or 0.0), 3),
                "raw_score": round(float(r[14]), 3) if r[14] is not None else None,
                "context_adjusted": bool(r[15]),
                "label": str(r[16]),
                "confidence": round(float(r[17] or 0.0), 2),
                "emotions": list(r[18] or []),
                "excerpt": str(r[19] or ""),
                "analyzer": str(r[20] or "e5+lexicon+thread"),
                "manual_override": bool(r[21]),
                "manual_note": str(r[22] or ""),
                "manual_updated_at": r[23].isoformat() if r[23] else None,
            }

        st_cols = """
            st.thread_id, st.thread_key, st.source_kind, st.category, st.platform,
            st.chat_id, st.canonical_chat_id, st.chat_name, st.is_group, st.l2_session_id,
            st.scope, st.started_at, st.ended_at, st.turn_count, st.message_count,
            st.participants, st.score, st.label, st.confidence,
            st.opening_score, st.closing_score, st.arc, st.emotions,
            st.topic, st.dialogue_preview, st.context_note, st.analyzer,
            st.manual_override, st.manual_note, st.manual_updated_at
        """
        sr_cols = """
            sr.sentiment_id, sr.source_kind, sr.source_id, sr.thread_key, sr.category, sr.platform,
            sr.chat_id, sr.chat_name, sr.is_group, sr.speaker_id, sr.speaker_name,
            sr.scope, sr.occurred_at, sr.score, sr.raw_score, sr.context_adjusted,
            sr.label, sr.confidence, sr.emotions, sr.excerpt, sr.analyzer,
            sr.manual_override, sr.manual_note, sr.manual_updated_at
        """

        with self._tx() as cur:
            # 1. Coverage stats (sources + thread-linked records + threads)
            cur.execute(f"SELECT COUNT(*) FROM memory_l1 WHERE {l1_scope_sql}")
            total_l1 = int(cur.fetchone()[0] or 0)
            cur.execute(f"SELECT COUNT(*) FROM messages_archive WHERE {ma_scope_sql}")
            total_msgs = int(cur.fetchone()[0] or 0)
            cur.execute(
                f"""
                SELECT source_kind,
                       COUNT(*) AS all_cnt,
                       COUNT(*) FILTER (WHERE thread_key IS NOT NULL) AS threaded_cnt,
                       COUNT(*) FILTER (WHERE context_adjusted) AS adj_cnt
                FROM sentiment_records sr
                WHERE {scope_sr}
                GROUP BY source_kind
                """
            )
            scored_map: dict[str, int] = {}
            threaded_map: dict[str, int] = {}
            total_adjusted = 0
            for r in cur.fetchall():
                sk = str(r[0])
                scored_map[sk] = int(r[1] or 0)
                threaded_map[sk] = int(r[2] or 0)
                total_adjusted += int(r[3] or 0)
            cur.execute(f"SELECT COUNT(*) FROM sentiment_threads st WHERE {scope_st}")
            threads_total_all = int(cur.fetchone()[0] or 0)

            scored_l1 = threaded_map.get("l1", 0)
            scored_msgs = threaded_map.get("message", 0)
            total_src = total_l1 + total_msgs
            total_sc = scored_l1 + scored_msgs
            legacy_unthreaded = max(0, (scored_map.get("l1", 0) + scored_map.get("message", 0)) - total_sc)
            coverage = {
                "total_l1": total_l1,
                "scored_l1": min(scored_l1, total_l1) if total_l1 else scored_l1,
                "pending_l1": max(0, total_l1 - scored_l1),
                "total_messages": total_msgs,
                "scored_messages": min(scored_msgs, total_msgs) if total_msgs else scored_msgs,
                "pending_messages": max(0, total_msgs - scored_msgs),
                "total_sources": total_src,
                "total_scored": total_sc,
                "pending_total": max(0, total_l1 - scored_l1) + max(0, total_msgs - scored_msgs),
                "threads_total": threads_total_all,
                "legacy_unthreaded": legacy_unthreaded,
                "context_adjusted_total": total_adjusted,
                "pct_covered": round(100.0 * min(total_sc, total_src) / total_src, 1) if total_src > 0 else 100.0,
            }

            where_sr, params_sr = _build_sr_where()
            where_st, params_st = _build_st_where()

            use_threads = view_mode == "threads" and threads_total_all > 0

            # Always count context-adjusted messages matching current filters
            cur.execute(
                f"""
                SELECT COUNT(*), COUNT(*) FILTER (WHERE sr.context_adjusted)
                FROM sentiment_records sr
                WHERE {where_sr}
                """,
                tuple(params_sr),
            )
            sr_cnt_row = cur.fetchone() or (0, 0)
            filtered_msg_total = int(sr_cnt_row[0] or 0)
            filtered_ctx_adj = int(sr_cnt_row[1] or 0)

            arc_counts: dict[str, int] = {}

            if use_threads:
                # 2A. Thread-level summary metrics (PRIMARY)
                cur.execute(
                    f"""
                    SELECT COUNT(*),
                           COALESCE(SUM(st.message_count), 0),
                           COALESCE(AVG(st.score), 0.0),
                           COUNT(*) FILTER (WHERE st.label = 'positive'),
                           COUNT(*) FILTER (WHERE st.label = 'neutral'),
                           COUNT(*) FILTER (WHERE st.label = 'negative')
                    FROM sentiment_threads st
                    WHERE {where_st}
                    """,
                    tuple(params_st),
                )
                st_row = cur.fetchone() or (0, 0, 0.0, 0, 0, 0)
                tot = int(st_row[0] or 0)
                msg_in_threads = int(st_row[1] or 0)
                avg_sc = round(float(st_row[2] or 0.0), 3)
                pos_c = int(st_row[3] or 0)
                neu_c = int(st_row[4] or 0)
                neg_c = int(st_row[5] or 0)

                # Arc distribution across threads
                cur.execute(
                    f"""
                    SELECT st.arc, COUNT(*)
                    FROM sentiment_threads st
                    WHERE {where_st}
                    GROUP BY st.arc
                    ORDER BY COUNT(*) DESC
                    """,
                    tuple(params_st),
                )
                arc_counts = {str(r[0]): int(r[1] or 0) for r in cur.fetchall()}

                # Previous equal window trend
                prev_avg: float | None = None
                trend_delta: float | None = None
                if cutoff is not None and prev_start is not None:
                    where_nt, params_nt = _build_st_where(include_time=False)
                    cur.execute(
                        f"""
                        SELECT COUNT(*), AVG(st.score)
                        FROM sentiment_threads st
                        WHERE {where_nt} AND st.ended_at >= %s AND st.ended_at < %s
                        """,
                        tuple(params_nt + [prev_start, cutoff]),
                    )
                    pr = cur.fetchone()
                    if pr and int(pr[0] or 0) >= 2 and pr[1] is not None:
                        prev_avg = round(float(pr[1]), 3)
                        trend_delta = round(avg_sc - prev_avg, 3)

                # Top emotions across threads
                cur.execute(
                    f"""
                    SELECT em, COUNT(*) AS cnt
                    FROM sentiment_threads st, LATERAL unnest(st.emotions) AS em
                    WHERE {where_st}
                    GROUP BY em
                    ORDER BY cnt DESC
                    LIMIT 8
                    """,
                    tuple(params_st),
                )
                top_emotions = [{"emotion": str(r[0]), "count": int(r[1])} for r in cur.fetchall()]

                # 3A. Category breakdown across threads
                where_cat, params_cat = _build_st_where(include_category=False, include_label=False)
                cur.execute(
                    f"""
                    SELECT st.category,
                           COUNT(*) AS threads_cnt,
                           COALESCE(SUM(st.message_count), 0) AS msgs_cnt,
                           COALESCE(AVG(st.score), 0.0),
                           COUNT(*) FILTER (WHERE st.label = 'positive'),
                           COUNT(*) FILTER (WHERE st.label = 'neutral'),
                           COUNT(*) FILTER (WHERE st.label = 'negative')
                    FROM sentiment_threads st
                    WHERE {where_cat}
                    GROUP BY st.category
                    ORDER BY COUNT(*) DESC
                    """,
                    tuple(params_cat),
                )
                by_category = [
                    {
                        "category": str(r[0]),
                        "total": int(r[1] or 0),
                        "threads_cnt": int(r[1] or 0),
                        "messages_cnt": int(r[2] or 0),
                        "avg_score": round(float(r[3] or 0.0), 3),
                        "mood_index_0_100": int(round((max(-1.0, min(1.0, float(r[3] or 0.0))) + 1.0) * 50.0)),
                        "positive_cnt": int(r[4] or 0),
                        "neutral_cnt": int(r[5] or 0),
                        "negative_cnt": int(r[6] or 0),
                    }
                    for r in cur.fetchall()
                ]

                # 4A. Speaker breakdown (context-aware per-speaker scores inside matching threads!)
                cur.execute(
                    f"""
                    SELECT COALESCE(sr.speaker_id, LOWER(sr.speaker_name)) AS sp_key,
                           MAX(sr.speaker_id) AS speaker_id,
                           MAX(sr.speaker_name) AS speaker_name,
                           COUNT(*) AS msg_cnt,
                           COUNT(DISTINCT sr.thread_key) AS threads_cnt,
                           COALESCE(AVG(sr.score), 0.0) AS avg_sc,
                           COUNT(*) FILTER (WHERE sr.label = 'positive') AS pos_c,
                           COUNT(*) FILTER (WHERE sr.label = 'neutral') AS neu_c,
                           COUNT(*) FILTER (WHERE sr.label = 'negative') AS neg_c
                    FROM sentiment_records sr
                    JOIN sentiment_threads st ON st.thread_key = sr.thread_key
                    WHERE {where_st} AND {scope_sr}
                    GROUP BY COALESCE(sr.speaker_id, LOWER(sr.speaker_name))
                    ORDER BY threads_cnt DESC, msg_cnt DESC
                    LIMIT 20
                    """,
                    tuple(params_st),
                )
                by_speaker = [
                    {
                        "speaker_key": str(r[0] or ""),
                        "speaker_id": str(r[1]) if r[1] else None,
                        "speaker_name": str(r[2] or r[0] or "?"),
                        "total": int(r[3] or 0),
                        "threads_cnt": int(r[4] or 0),
                        "avg_score": round(float(r[5] or 0.0), 3),
                        "positive_cnt": int(r[6] or 0),
                        "neutral_cnt": int(r[7] or 0),
                        "negative_cnt": int(r[8] or 0),
                    }
                    for r in cur.fetchall()
                ]

                # 5A. Chat / Zone breakdown by threads
                cur.execute(
                    f"""
                    SELECT st.category,
                           st.platform,
                           COALESCE(NULLIF(BTRIM(st.canonical_chat_id), ''), st.chat_id) AS eff_chat_id,
                           MAX(st.chat_name) AS chat_name,
                           BOOL_OR(st.is_group) AS is_group,
                           COUNT(*) AS threads_cnt,
                           COALESCE(SUM(st.message_count), 0) AS msgs_cnt,
                           COALESCE(AVG(st.score), 0.0) AS avg_sc,
                           COUNT(*) FILTER (WHERE st.label = 'positive') AS pos_c,
                           COUNT(*) FILTER (WHERE st.label = 'neutral') AS neu_c,
                           COUNT(*) FILTER (WHERE st.label = 'negative') AS neg_c,
                           MAX(st.ended_at) AS latest_at
                    FROM sentiment_threads st
                    WHERE {where_st}
                    GROUP BY st.category, st.platform, COALESCE(NULLIF(BTRIM(st.canonical_chat_id), ''), st.chat_id)
                    ORDER BY threads_cnt DESC, msgs_cnt DESC
                    LIMIT 35
                    """,
                    tuple(params_st),
                )
                by_chat = [
                    {
                        "category": str(r[0]),
                        "platform": str(r[1]),
                        "chat_id": str(r[2] or ""),
                        "chat_name": str(r[3] or r[2] or "?"),
                        "is_group": bool(r[4]),
                        "total": int(r[5] or 0),
                        "threads_cnt": int(r[5] or 0),
                        "messages_cnt": int(r[6] or 0),
                        "avg_score": round(float(r[7] or 0.0), 3),
                        "positive_cnt": int(r[8] or 0),
                        "neutral_cnt": int(r[9] or 0),
                        "negative_cnt": int(r[10] or 0),
                        "latest_at": r[11].isoformat() if r[11] else None,
                    }
                    for r in cur.fetchall()
                ]

                # 6A. Daily timeline buckets across threads
                cur.execute(
                    f"""
                    SELECT day_bucket, avg_sc, pos_c, neu_c, neg_c, tot, msgs
                    FROM (
                        SELECT TO_CHAR(st.ended_at AT TIME ZONE 'Europe/Warsaw', 'YYYY-MM-DD') AS day_bucket,
                               COALESCE(AVG(st.score), 0.0) AS avg_sc,
                               COUNT(*) FILTER (WHERE st.label = 'positive') AS pos_c,
                               COUNT(*) FILTER (WHERE st.label = 'neutral') AS neu_c,
                               COUNT(*) FILTER (WHERE st.label = 'negative') AS neg_c,
                               COUNT(*) AS tot,
                               COALESCE(SUM(st.message_count), 0) AS msgs
                        FROM sentiment_threads st
                        WHERE {where_st}
                        GROUP BY day_bucket
                        ORDER BY day_bucket DESC
                        LIMIT 90
                    ) sub
                    ORDER BY day_bucket ASC
                    """,
                    tuple(params_st),
                )
                timeline = [
                    {
                        "day": str(r[0]),
                        "avg_score": round(float(r[1] or 0.0), 3),
                        "pos": int(r[2] or 0),
                        "neu": int(r[3] or 0),
                        "neg": int(r[4] or 0),
                        "total": int(r[5] or 0),
                        "messages": int(r[6] or 0),
                    }
                    for r in cur.fetchall()
                ]

                summary = {
                    "unit": "threads",
                    "total": tot,
                    "threads_total": tot,
                    "messages_total": msg_in_threads,
                    "context_adjusted_count": filtered_ctx_adj,
                    "context_adjusted_pct": round(100.0 * filtered_ctx_adj / filtered_msg_total, 1) if filtered_msg_total else 0.0,
                    "avg_score": avg_sc,
                    "mood_index_0_100": int(round((max(-1.0, min(1.0, avg_sc)) + 1.0) * 50.0)),
                    "prev_avg_score": prev_avg,
                    "trend_delta": trend_delta,
                    "positive_cnt": pos_c,
                    "neutral_cnt": neu_c,
                    "negative_cnt": neg_c,
                    "positive_pct": round(100.0 * pos_c / tot, 1) if tot else 0.0,
                    "neutral_pct": round(100.0 * neu_c / tot, 1) if tot else 0.0,
                    "negative_pct": round(100.0 * neg_c / tot, 1) if tot else 0.0,
                    "top_emotions": top_emotions,
                    "arc_counts": arc_counts,
                }
            else:
                # 2B. Message-level view (still using context-adjusted turn scores!)
                cur.execute(
                    f"""
                    SELECT COUNT(*),
                           COUNT(DISTINCT sr.thread_key),
                           COALESCE(AVG(sr.score), 0.0),
                           COUNT(*) FILTER (WHERE sr.label = 'positive'),
                           COUNT(*) FILTER (WHERE sr.label = 'neutral'),
                           COUNT(*) FILTER (WHERE sr.label = 'negative')
                    FROM sentiment_records sr
                    WHERE {where_sr}
                    """,
                    tuple(params_sr),
                )
                sr_row = cur.fetchone() or (0, 0, 0.0, 0, 0, 0)
                tot = int(sr_row[0] or 0)
                th_cnt = int(sr_row[1] or 0)
                avg_sc = round(float(sr_row[2] or 0.0), 3)
                pos_c = int(sr_row[3] or 0)
                neu_c = int(sr_row[4] or 0)
                neg_c = int(sr_row[5] or 0)

                prev_avg = None
                trend_delta = None
                if cutoff is not None and prev_start is not None:
                    where_nt, params_nt = _build_sr_where(include_time=False)
                    cur.execute(
                        f"""
                        SELECT COUNT(*), AVG(sr.score)
                        FROM sentiment_records sr
                        WHERE {where_nt} AND sr.occurred_at >= %s AND sr.occurred_at < %s
                        """,
                        tuple(params_nt + [prev_start, cutoff]),
                    )
                    pr = cur.fetchone()
                    if pr and int(pr[0] or 0) >= 2 and pr[1] is not None:
                        prev_avg = round(float(pr[1]), 3)
                        trend_delta = round(avg_sc - prev_avg, 3)

                cur.execute(
                    f"""
                    SELECT em, COUNT(*) AS cnt
                    FROM sentiment_records sr, LATERAL unnest(sr.emotions) AS em
                    WHERE {where_sr}
                    GROUP BY em
                    ORDER BY cnt DESC
                    LIMIT 8
                    """,
                    tuple(params_sr),
                )
                top_emotions = [{"emotion": str(r[0]), "count": int(r[1])} for r in cur.fetchall()]

                where_cat, params_cat = _build_sr_where(include_category=False, include_label=False)
                cur.execute(
                    f"""
                    SELECT sr.category,
                           COUNT(*),
                           COUNT(DISTINCT sr.thread_key),
                           COALESCE(AVG(sr.score), 0.0),
                           COUNT(*) FILTER (WHERE sr.label = 'positive'),
                           COUNT(*) FILTER (WHERE sr.label = 'neutral'),
                           COUNT(*) FILTER (WHERE sr.label = 'negative')
                    FROM sentiment_records sr
                    WHERE {where_cat}
                    GROUP BY sr.category
                    ORDER BY COUNT(*) DESC
                    """,
                    tuple(params_cat),
                )
                by_category = [
                    {
                        "category": str(r[0]),
                        "total": int(r[1] or 0),
                        "messages_cnt": int(r[1] or 0),
                        "threads_cnt": int(r[2] or 0),
                        "avg_score": round(float(r[3] or 0.0), 3),
                        "mood_index_0_100": int(round((max(-1.0, min(1.0, float(r[3] or 0.0))) + 1.0) * 50.0)),
                        "positive_cnt": int(r[4] or 0),
                        "neutral_cnt": int(r[5] or 0),
                        "negative_cnt": int(r[6] or 0),
                    }
                    for r in cur.fetchall()
                ]

                cur.execute(
                    f"""
                    SELECT COALESCE(sr.speaker_id, LOWER(sr.speaker_name)) AS sp_key,
                           MAX(sr.speaker_id) AS speaker_id,
                           MAX(sr.speaker_name) AS speaker_name,
                           COUNT(*) AS total,
                           COUNT(DISTINCT sr.thread_key) AS threads_cnt,
                           COALESCE(AVG(sr.score), 0.0) AS avg_sc,
                           COUNT(*) FILTER (WHERE sr.label = 'positive') AS pos_c,
                           COUNT(*) FILTER (WHERE sr.label = 'neutral') AS neu_c,
                           COUNT(*) FILTER (WHERE sr.label = 'negative') AS neg_c
                    FROM sentiment_records sr
                    WHERE {where_sr}
                    GROUP BY COALESCE(sr.speaker_id, LOWER(sr.speaker_name))
                    ORDER BY total DESC
                    LIMIT 20
                    """,
                    tuple(params_sr),
                )
                by_speaker = [
                    {
                        "speaker_key": str(r[0] or ""),
                        "speaker_id": str(r[1]) if r[1] else None,
                        "speaker_name": str(r[2] or r[0] or "?"),
                        "total": int(r[3] or 0),
                        "threads_cnt": int(r[4] or 0),
                        "avg_score": round(float(r[5] or 0.0), 3),
                        "positive_cnt": int(r[6] or 0),
                        "neutral_cnt": int(r[7] or 0),
                        "negative_cnt": int(r[8] or 0),
                    }
                    for r in cur.fetchall()
                ]

                cur.execute(
                    f"""
                    SELECT sr.category,
                           sr.platform,
                           sr.chat_id,
                           MAX(sr.chat_name) AS chat_name,
                           BOOL_OR(sr.is_group) AS is_group,
                           COUNT(*) AS total,
                           COUNT(DISTINCT sr.thread_key) AS threads_cnt,
                           COALESCE(AVG(sr.score), 0.0) AS avg_sc,
                           COUNT(*) FILTER (WHERE sr.label = 'positive') AS pos_c,
                           COUNT(*) FILTER (WHERE sr.label = 'neutral') AS neu_c,
                           COUNT(*) FILTER (WHERE sr.label = 'negative') AS neg_c,
                           MAX(sr.occurred_at) AS latest_at
                    FROM sentiment_records sr
                    WHERE {where_sr}
                    GROUP BY sr.category, sr.platform, sr.chat_id
                    ORDER BY total DESC
                    LIMIT 35
                    """,
                    tuple(params_sr),
                )
                by_chat = [
                    {
                        "category": str(r[0]),
                        "platform": str(r[1]),
                        "chat_id": str(r[2] or ""),
                        "chat_name": str(r[3] or r[2] or "?"),
                        "is_group": bool(r[4]),
                        "total": int(r[5] or 0),
                        "messages_cnt": int(r[5] or 0),
                        "threads_cnt": int(r[6] or 0),
                        "avg_score": round(float(r[7] or 0.0), 3),
                        "positive_cnt": int(r[8] or 0),
                        "neutral_cnt": int(r[9] or 0),
                        "negative_cnt": int(r[10] or 0),
                        "latest_at": r[11].isoformat() if r[11] else None,
                    }
                    for r in cur.fetchall()
                ]

                cur.execute(
                    f"""
                    SELECT day_bucket, avg_sc, pos_c, neu_c, neg_c, tot
                    FROM (
                        SELECT TO_CHAR(sr.occurred_at AT TIME ZONE 'Europe/Warsaw', 'YYYY-MM-DD') AS day_bucket,
                               COALESCE(AVG(sr.score), 0.0) AS avg_sc,
                               COUNT(*) FILTER (WHERE sr.label = 'positive') AS pos_c,
                               COUNT(*) FILTER (WHERE sr.label = 'neutral') AS neu_c,
                               COUNT(*) FILTER (WHERE sr.label = 'negative') AS neg_c,
                               COUNT(*) AS tot
                        FROM sentiment_records sr
                        WHERE {where_sr}
                        GROUP BY day_bucket
                        ORDER BY day_bucket DESC
                        LIMIT 90
                    ) sub
                    ORDER BY day_bucket ASC
                    """,
                    tuple(params_sr),
                )
                timeline = [
                    {
                        "day": str(r[0]),
                        "avg_score": round(float(r[1] or 0.0), 3),
                        "pos": int(r[2] or 0),
                        "neu": int(r[3] or 0),
                        "neg": int(r[4] or 0),
                        "total": int(r[5] or 0),
                        "messages": int(r[5] or 0),
                    }
                    for r in cur.fetchall()
                ]

                summary = {
                    "unit": "messages",
                    "total": tot,
                    "threads_total": th_cnt,
                    "messages_total": tot,
                    "context_adjusted_count": filtered_ctx_adj,
                    "context_adjusted_pct": round(100.0 * filtered_ctx_adj / tot, 1) if tot else 0.0,
                    "avg_score": avg_sc,
                    "mood_index_0_100": int(round((max(-1.0, min(1.0, avg_sc)) + 1.0) * 50.0)),
                    "prev_avg_score": prev_avg,
                    "trend_delta": trend_delta,
                    "positive_cnt": pos_c,
                    "neutral_cnt": neu_c,
                    "negative_cnt": neg_c,
                    "positive_pct": round(100.0 * pos_c / tot, 1) if tot else 0.0,
                    "neutral_pct": round(100.0 * neu_c / tot, 1) if tot else 0.0,
                    "negative_pct": round(100.0 * neg_c / tot, 1) if tot else 0.0,
                    "top_emotions": top_emotions,
                    "arc_counts": arc_counts,
                }

            # 7. Threads drilldown + contextual messages drilldown (skip unused queries when slim flags set)
            order_st = self._sentiment_order_sql("threads", sort_f)
            order_sr = self._sentiment_order_sql("messages", sort_f)
            threads: list[dict[str, Any]] = []
            items: list[dict[str, Any]] = []
            if include_rows:
                if include_both_views or use_threads:
                    cur.execute(
                        f"SELECT {st_cols} FROM sentiment_threads st WHERE {where_st} ORDER BY {order_st} LIMIT %s",
                        tuple(params_st + [lim]),
                    )
                    threads = [_row_to_thread(r) for r in cur.fetchall()]
                if include_both_views or not use_threads:
                    cur.execute(
                        f"SELECT {sr_cols} FROM sentiment_records sr WHERE {where_sr} ORDER BY {order_sr} LIMIT %s",
                        tuple(params_sr + [lim]),
                    )
                    items = [_row_to_item(r) for r in cur.fetchall()]

            # 8. Thread-level samples for local LLM descriptive synthesis (only when needed for AI report!)
            pos_threads: list[dict[str, Any]] = []
            neg_threads: list[dict[str, Any]] = []
            resolved_threads: list[dict[str, Any]] = []
            pos_samples: list[dict[str, Any]] = []
            neg_samples: list[dict[str, Any]] = []
            if include_samples:
                cur.execute(
                    f"SELECT {st_cols} FROM sentiment_threads st WHERE {where_st} AND st.label = 'positive' ORDER BY st.score DESC, st.message_count DESC, st.ended_at DESC LIMIT 6",
                    tuple(params_st),
                )
                pos_threads = [_row_to_thread(r) for r in cur.fetchall()]
                cur.execute(
                    f"SELECT {st_cols} FROM sentiment_threads st WHERE {where_st} AND st.label = 'negative' ORDER BY st.score ASC, st.message_count DESC, st.ended_at DESC LIMIT 6",
                    tuple(params_st),
                )
                neg_threads = [_row_to_thread(r) for r in cur.fetchall()]
                cur.execute(
                    f"SELECT {st_cols} FROM sentiment_threads st WHERE {where_st} AND st.arc = 'resolution_positive' ORDER BY st.ended_at DESC LIMIT 4",
                    tuple(params_st),
                )
                resolved_threads = [_row_to_thread(r) for r in cur.fetchall()]
                if not threads:
                    cur.execute(
                        f"SELECT {sr_cols} FROM sentiment_records sr WHERE {where_sr} AND sr.label = 'positive' ORDER BY sr.score DESC, sr.occurred_at DESC LIMIT 6",
                        tuple(params_sr),
                    )
                    pos_samples = [_row_to_item(r) for r in cur.fetchall()]
                    cur.execute(
                        f"SELECT {sr_cols} FROM sentiment_records sr WHERE {where_sr} AND sr.label = 'negative' ORDER BY sr.score ASC, sr.occurred_at DESC LIMIT 6",
                        tuple(params_sr),
                    )
                    neg_samples = [_row_to_item(r) for r in cur.fetchall()]

            # 9. Filter dropdown options
            avail_chats: list[dict[str, Any]] = []
            avail_speakers: list[dict[str, Any]] = []
            if include_meta:
                cur.execute(
                    f"""
                    SELECT DISTINCT sr.category, sr.platform, sr.chat_id, sr.chat_name, sr.is_group
                    FROM sentiment_records sr
                    WHERE {scope_sr}
                    ORDER BY sr.chat_name ASC
                    LIMIT 120
                    """
                )
                avail_chats = [
                    {
                        "category": str(r[0]),
                        "platform": str(r[1]),
                        "chat_id": str(r[2] or ""),
                        "chat_name": str(r[3] or r[2] or "?"),
                        "is_group": bool(r[4]),
                    }
                    for r in cur.fetchall()
                ]
                cur.execute(
                    f"""
                    SELECT COALESCE(sr.speaker_id, LOWER(sr.speaker_name)) AS sp_key,
                           MAX(sr.speaker_id) AS sid,
                           MAX(sr.speaker_name) AS sname,
                           COUNT(*) AS cnt
                    FROM sentiment_records sr
                    WHERE {scope_sr}
                    GROUP BY COALESCE(sr.speaker_id, LOWER(sr.speaker_name))
                    ORDER BY cnt DESC
                    LIMIT 40
                    """
                )
                avail_speakers = [
                    {"key": str(r[0]), "speaker_id": str(r[1]) if r[1] else None, "speaker_name": str(r[2] or r[0]), "count": int(r[3])}
                    for r in cur.fetchall()
                ]

        return {
            "debug_mode": include_vaults,
            "view": "threads" if use_threads else "messages",
            "filters": {
                "category": cat,
                "days": d_int,
                "date_from": df_s,
                "date_to": dt_s,
                "platform": plat_f,
                "chat_id": cid_f,
                "zone": zone_f,
                "speaker": sp_f,
                "label": lbl_f,
                "arc": arc_f,
                "override_filter": ov_f,
                "sort": sort_f,
                "q": q_f,
                "view": view_mode,
            },
            "coverage": coverage,
            "summary": summary,
            "by_category": by_category,
            "by_speaker": by_speaker,
            "by_chat": by_chat,
            "timeline": timeline,
            "threads": threads,
            "items": items,
            "samples_for_report": {
                "positive_threads": pos_threads,
                "negative_threads": neg_threads,
                "resolved_threads": resolved_threads,
                "recent_threads": threads[:5],
                "positive": pos_samples,
                "negative": neg_samples,
                "recent": items[:6],
            },
            "filters_meta": {
                "chats": avail_chats,
                "speakers": avail_speakers,
            },
        }

    def search_sentiment(
        self,
        *,
        category: str = "all",
        days: int = 90,
        date_from: str = "",
        date_to: str = "",
        platform: str = "",
        chat_id: str = "",
        zone: str = "",
        speaker: str = "",
        label: str = "",
        arc: str = "",
        override_filter: str = "",
        sort: str = "date_desc",
        q: str = "",
        view: str = "threads",
        include_vaults: bool = False,
        limit: int = 40,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Fast lightweight paginated search over conversation threads OR contextual records (for async UI search)."""
        import time as _time  # noqa: PLC0415

        t0 = _time.monotonic()
        cat = (category or "all").strip().lower()
        if cat not in ("all", "residents_dm", "home_voice", "group_chats", "other_dm"):
            cat = "all"
        view_mode = (view or "threads").strip().lower()
        if view_mode not in ("threads", "messages"):
            view_mode = "threads"
        d_int = max(0, min(int(days if days is not None else 90), 3650))
        df_s = (date_from or "").strip()
        dt_s = (date_to or "").strip()
        plat_f = (platform or "").strip().lower()
        cid_f = (chat_id or "").strip()
        zone_f = (zone or "").strip().lower()
        sp_f = (speaker or "").strip().lower()
        lbl_f = (label or "").strip().lower()
        arc_f = (arc or "").strip().lower()
        ov_f = (override_filter or "").strip().lower()
        sort_f = (sort or "date_desc").strip().lower()
        q_f = (q or "").strip()
        lim = max(5, min(int(limit), 150))
        off = max(0, int(offset))

        cutoff, end_cutoff, _ = self._parse_sentiment_time_bounds(d_int, df_s, dt_s)
        scope_sr = "TRUE" if include_vaults else "sr.scope NOT LIKE 'PRIVATE:%%'"
        scope_st = "TRUE" if include_vaults else "st.scope NOT LIKE 'PRIVATE:%%'"

        def _split_sf(raw: str, *, lower: bool = False) -> list[str]:
            s = (raw or "").strip()
            if not s or s.lower() == "all":
                return []
            res: list[str] = []
            for p in s.split(","):
                v = p.strip()
                if not v or v.lower() == "all":
                    continue
                if lower:
                    v = v.lower()
                if v not in res:
                    res.append(v)
            return res

        plat_vals = _split_sf(plat_f, lower=True)
        cid_vals = _split_sf(cid_f)
        zone_vals = _split_sf(zone_f, lower=True)
        sp_vals = _split_sf(sp_f, lower=True)
        lbl_vals = [x for x in _split_sf(lbl_f, lower=True) if x in ("positive", "neutral", "negative")]
        arc_vals = _split_sf(arc_f, lower=True)
        ov_vals = _split_sf(ov_f, lower=True)

        with self._tx() as cur:
            if view_mode == "threads":
                clauses = [scope_st]
                params: list[Any] = []
                if cutoff is not None:
                    clauses.append("st.ended_at >= %s")
                    params.append(cutoff)
                if end_cutoff is not None:
                    clauses.append("st.ended_at <= %s")
                    params.append(end_cutoff)
                if cat != "all":
                    clauses.append("st.category = %s")
                    params.append(cat)
                if plat_vals:
                    clauses.append("st.platform = ANY(%s)")
                    params.append(plat_vals)
                if cid_vals:
                    clauses.append("st.chat_id = ANY(%s)")
                    params.append(cid_vals)
                if zone_vals:
                    clauses.append("st.source_kind = 'l1' AND LOWER(st.chat_id) = ANY(%s)")
                    params.append(zone_vals)
                if sp_vals:
                    sp_or = ["st.participant_ids && %s::text[]"]
                    params.append(sp_vals)
                    for sv in sp_vals:
                        sp_or.append("LOWER(st.participants::text) LIKE %s")
                        params.append(f"%{sv}%")
                    clauses.append("(" + " OR ".join(sp_or) + ")")
                if lbl_vals:
                    clauses.append("st.label = ANY(%s)")
                    params.append(lbl_vals)
                if arc_vals:
                    clauses.append("st.arc = ANY(%s)")
                    params.append(arc_vals)
                if ov_vals:
                    ov_or: list[str] = []
                    if "manual" in ov_vals:
                        ov_or.append(
                            "(st.manual_override = TRUE OR EXISTS (SELECT 1 FROM sentiment_records sr_m WHERE sr_m.thread_key = st.thread_key AND sr_m.manual_override = TRUE))"
                        )
                    if "context_adjusted" in ov_vals:
                        ov_or.append(
                            "EXISTS (SELECT 1 FROM sentiment_records sr_c WHERE sr_c.thread_key = st.thread_key AND sr_c.context_adjusted = TRUE)"
                        )
                    if "auto" in ov_vals:
                        ov_or.append("st.manual_override = FALSE")
                    if ov_or:
                        clauses.append("(" + " OR ".join(ov_or) + ")")
                if q_f:
                    clauses.append(
                        "(st.topic ILIKE %s OR st.dialogue_preview ILIKE %s OR st.chat_name ILIKE %s "
                        "OR st.context_note ILIKE %s OR st.manual_note ILIKE %s "
                        "OR EXISTS (SELECT 1 FROM sentiment_records sr_q WHERE sr_q.thread_key = st.thread_key AND (sr_q.excerpt ILIKE %s OR sr_q.speaker_name ILIKE %s)))"
                    )
                    pat = f"%{q_f}%"
                    params.extend([pat, pat, pat, pat, pat, pat, pat])
                where_sql = " AND ".join(clauses)
                order_sql = self._sentiment_order_sql("threads", sort_f)

                cur.execute(f"SELECT COUNT(*), COALESCE(SUM(st.message_count), 0) FROM sentiment_threads st WHERE {where_sql}", tuple(params))
                cnt_r = cur.fetchone() or (0, 0)
                total_matched = int(cnt_r[0] or 0)
                total_msgs = int(cnt_r[1] or 0)

                cur.execute(
                    f"""
                    SELECT st.thread_id, st.thread_key, st.source_kind, st.category, st.platform,
                           st.chat_id, st.canonical_chat_id, st.chat_name, st.is_group, st.l2_session_id,
                           st.scope, st.started_at, st.ended_at, st.turn_count, st.message_count,
                           st.participants, st.score, st.label, st.confidence,
                           st.opening_score, st.closing_score, st.arc, st.emotions,
                           st.topic, st.dialogue_preview, st.context_note, st.analyzer,
                           st.manual_override, st.manual_note, st.manual_updated_at
                    FROM sentiment_threads st
                    WHERE {where_sql}
                    ORDER BY {order_sql}
                    LIMIT %s OFFSET %s
                    """,
                    tuple(params + [lim, off]),
                )
                threads = [
                    {
                        "thread_id": int(r[0]),
                        "thread_key": str(r[1]),
                        "source_kind": str(r[2]),
                        "category": str(r[3]),
                        "platform": str(r[4]),
                        "chat_id": str(r[5] or ""),
                        "canonical_chat_id": str(r[6] or ""),
                        "chat_name": str(r[7] or ""),
                        "is_group": bool(r[8]),
                        "l2_session_id": str(r[9]) if r[9] else None,
                        "scope": str(r[10] or "HOUSEHOLD"),
                        "started_at": r[11].isoformat() if r[11] else None,
                        "ended_at": r[12].isoformat() if r[12] else None,
                        "turn_count": int(r[13] or 1),
                        "message_count": int(r[14] or 1),
                        "participants": list(r[15] or []),
                        "score": round(float(r[16] or 0.0), 3),
                        "label": str(r[17]),
                        "confidence": round(float(r[18] or 0.0), 2),
                        "opening_score": round(float(r[19] or 0.0), 3),
                        "closing_score": round(float(r[20] or 0.0), 3),
                        "arc": str(r[21] or "steady_neutral"),
                        "emotions": list(r[22] or []),
                        "topic": str(r[23] or ""),
                        "dialogue_preview": str(r[24] or ""),
                        "context_note": str(r[25] or ""),
                        "analyzer": str(r[26] or "e5+lexicon+thread"),
                        "manual_override": bool(r[27]),
                        "manual_note": str(r[28] or ""),
                        "manual_updated_at": r[29].isoformat() if r[29] else None,
                    }
                    for r in cur.fetchall()
                ]
                return {
                    "view": "threads",
                    "total_matched": total_matched,
                    "total_messages": total_msgs,
                    "limit": lim,
                    "offset": off,
                    "has_more": (off + len(threads)) < total_matched,
                    "elapsed_ms": round((_time.monotonic() - t0) * 1000.0, 1),
                    "threads": threads,
                    "items": [],
                }

            # Messages view
            clauses = [scope_sr]
            params = []
            if cutoff is not None:
                clauses.append("sr.occurred_at >= %s")
                params.append(cutoff)
            if end_cutoff is not None:
                clauses.append("sr.occurred_at <= %s")
                params.append(end_cutoff)
            if cat != "all":
                clauses.append("sr.category = %s")
                params.append(cat)
            if plat_vals:
                clauses.append("sr.platform = ANY(%s)")
                params.append(plat_vals)
            if cid_vals:
                clauses.append("sr.chat_id = ANY(%s)")
                params.append(cid_vals)
            if zone_vals:
                clauses.append("sr.source_kind = 'l1' AND LOWER(sr.chat_id) = ANY(%s)")
                params.append(zone_vals)
            if sp_vals:
                sp_or = ["LOWER(COALESCE(sr.speaker_id, '')) = ANY(%s)"]
                params.append(sp_vals)
                for sv in sp_vals:
                    sp_or.append("LOWER(sr.speaker_name) LIKE %s")
                    params.append(f"%{sv}%")
                clauses.append("(" + " OR ".join(sp_or) + ")")
            if lbl_vals:
                clauses.append("sr.label = ANY(%s)")
                params.append(lbl_vals)
            if ov_vals:
                ov_or = []
                if "manual" in ov_vals:
                    ov_or.append("sr.manual_override = TRUE")
                if "context_adjusted" in ov_vals:
                    ov_or.append("sr.context_adjusted = TRUE")
                if "auto" in ov_vals:
                    ov_or.append("sr.manual_override = FALSE")
                if ov_or:
                    clauses.append("(" + " OR ".join(ov_or) + ")")
            if q_f:
                clauses.append(
                    "(sr.excerpt ILIKE %s OR sr.chat_name ILIKE %s OR sr.speaker_name ILIKE %s OR sr.manual_note ILIKE %s)"
                )
                pat = f"%{q_f}%"
                params.extend([pat, pat, pat, pat])
            where_sql = " AND ".join(clauses)
            order_sql = self._sentiment_order_sql("messages", sort_f)

            cur.execute(f"SELECT COUNT(*) FROM sentiment_records sr WHERE {where_sql}", tuple(params))
            total_matched = int((cur.fetchone() or (0,))[0] or 0)
            cur.execute(
                f"""
                SELECT sr.sentiment_id, sr.source_kind, sr.source_id, sr.thread_key, sr.category, sr.platform,
                       sr.chat_id, sr.chat_name, sr.is_group, sr.speaker_id, sr.speaker_name,
                       sr.scope, sr.occurred_at, sr.score, sr.raw_score, sr.context_adjusted,
                       sr.label, sr.confidence, sr.emotions, sr.excerpt, sr.analyzer,
                       sr.manual_override, sr.manual_note, sr.manual_updated_at
                FROM sentiment_records sr
                WHERE {where_sql}
                ORDER BY {order_sql}
                LIMIT %s OFFSET %s
                """,
                tuple(params + [lim, off]),
            )
            items = [
                {
                    "sentiment_id": int(r[0]),
                    "source_kind": str(r[1]),
                    "source_id": int(r[2]),
                    "thread_key": str(r[3]) if r[3] else None,
                    "category": str(r[4]),
                    "platform": str(r[5]),
                    "chat_id": str(r[6] or ""),
                    "chat_name": str(r[7] or ""),
                    "is_group": bool(r[8]),
                    "speaker_id": str(r[9]) if r[9] else None,
                    "speaker_name": str(r[10] or "?"),
                    "scope": str(r[11] or "HOUSEHOLD"),
                    "occurred_at": r[12].isoformat() if r[12] else None,
                    "score": round(float(r[13] or 0.0), 3),
                    "raw_score": round(float(r[14]), 3) if r[14] is not None else None,
                    "context_adjusted": bool(r[15]),
                    "label": str(r[16]),
                    "confidence": round(float(r[17] or 0.0), 2),
                    "emotions": list(r[18] or []),
                    "excerpt": str(r[19] or ""),
                    "analyzer": str(r[20] or "e5+lexicon+thread"),
                    "manual_override": bool(r[21]),
                    "manual_note": str(r[22] or ""),
                    "manual_updated_at": r[23].isoformat() if r[23] else None,
                }
                for r in cur.fetchall()
            ]
            return {
                "view": "messages",
                "total_matched": total_matched,
                "total_messages": total_matched,
                "limit": lim,
                "offset": off,
                "has_more": (off + len(items)) < total_matched,
                "elapsed_ms": round((_time.monotonic() - t0) * 1000.0, 1),
                "threads": [],
                "items": items,
            }

    def override_sentiment_thread(
        self,
        thread_key: str,
        *,
        label: str | None = None,
        score: float | None = None,
        arc: str | None = None,
        emotions: Sequence[str] | None = None,
        manual_note: str = "",
        propagate_to_turns: bool = False,
        reset: bool = False,
        include_vaults: bool = False,
    ) -> dict[str, Any]:
        """Manually override (or reset to auto) a conversation thread's sentiment — preserved across backfills."""
        tkey = (thread_key or "").strip()
        if not tkey:
            raise ValueError("Brak identyfikatora wątku (thread_key)")
        scope_guard = "TRUE" if include_vaults else "scope NOT LIKE 'PRIVATE:%%'"

        valid_arcs = {
            "resolution_positive",
            "escalation",
            "sustained_positive",
            "sustained_negative",
            "mixed_dynamic",
            "steady_neutral",
        }
        with self._tx() as cur:
            cur.execute(
                f"""
                SELECT thread_id, source_kind, platform, canonical_chat_id, started_at, score, label, arc, emotions
                FROM sentiment_threads
                WHERE thread_key = %s AND {scope_guard}
                LIMIT 1
                """,
                (tkey,),
            )
            row = cur.fetchone()
            if not row:
                raise ValueError("Nie znaleziono wątku (lub brak dostępu bez trybu Debug).")
            source_kind, platform, canon_id, started_at = str(row[1]), str(row[2]), str(row[3] or ""), row[4]

            if reset:
                cur.execute(
                    """
                    UPDATE sentiment_threads
                    SET manual_override = FALSE,
                        manual_note = '',
                        manual_updated_at = NULL
                    WHERE thread_key = %s
                    """,
                    (tkey,),
                )
                return {
                    "ok": True,
                    "reset": True,
                    "thread_key": tkey,
                    "source_kind": source_kind,
                    "platform": platform,
                    "canonical_chat_id": canon_id,
                    "started_at": started_at,
                }

            eff_label = (label or "").strip().lower()
            if eff_label not in ("positive", "neutral", "negative"):
                if score is not None:
                    sc_tmp = float(score)
                    eff_label = "positive" if sc_tmp >= 0.18 else ("negative" if sc_tmp <= -0.18 else "neutral")
                else:
                    raise ValueError("Nieprawidłowy sentyment (dozwolone: positive, neutral, negative).")

            if score is None:
                eff_score = 0.55 if eff_label == "positive" else (-0.55 if eff_label == "negative" else 0.0)
            else:
                eff_score = round(max(-1.0, min(1.0, float(score))), 4)
                # Ensure label & score polarity never contradict each other
                if eff_label == "positive" and eff_score < 0.18:
                    eff_score = 0.25
                elif eff_label == "negative" and eff_score > -0.18:
                    eff_score = -0.25
                elif eff_label == "neutral" and abs(eff_score) >= 0.18:
                    eff_score = 0.0

            eff_arc = (arc or "").strip().lower()
            if eff_arc not in valid_arcs:
                eff_arc = str(row[7] or "steady_neutral")
            clean_emos = (
                [str(e).strip()[:40] for e in emotions if str(e).strip()][:4]
                if emotions is not None
                else list(row[8] or [])
            )
            note_clean = str(manual_note or "").strip()[:260]

            cur.execute(
                """
                UPDATE sentiment_threads
                SET score = %s,
                    label = %s,
                    confidence = 1.0,
                    arc = %s,
                    emotions = %s,
                    analyzer = 'manual',
                    manual_override = TRUE,
                    manual_note = %s,
                    manual_updated_at = NOW(),
                    analyzed_at = NOW()
                WHERE thread_key = %s
                """,
                (eff_score, eff_label, eff_arc, clean_emos, note_clean, tkey),
            )
            turns_updated = 0
            if propagate_to_turns:
                cur.execute(
                    """
                    UPDATE sentiment_records
                    SET score = ROUND(GREATEST(-1.0, LEAST(1.0, (0.40 * COALESCE(raw_score, score) + 0.60 * %s)))::numeric, 4),
                        label = CASE
                            WHEN (0.40 * COALESCE(raw_score, score) + 0.60 * %s) >= 0.18 THEN 'positive'
                            WHEN (0.40 * COALESCE(raw_score, score) + 0.60 * %s) <= -0.18 THEN 'negative'
                            ELSE 'neutral'
                        END,
                        context_adjusted = TRUE,
                        analyzed_at = NOW()
                    WHERE thread_key = %s AND NOT manual_override
                    """,
                    (eff_score, eff_score, eff_score, tkey),
                )
                turns_updated = int(cur.rowcount or 0)

            cur.execute(
                "SELECT dialogue_preview, topic, category FROM sentiment_threads WHERE thread_key = %s",
                (tkey,),
            )
            t_meta = cur.fetchone()
            t_sample = ""
            t_cat = "all"
            if t_meta:
                t_sample = str(t_meta[0] or t_meta[1] or "").strip()
                t_cat = str(t_meta[2] or "all").strip()
            if len(t_sample) >= 4:
                try:
                    cur.execute(
                        """
                        INSERT INTO sentiment_training_examples (
                            text_sample, label, score, emotions, category, source, source_ref, note, created_at
                        ) VALUES (%s, %s, %s, %s, %s, 'thread_override', %s, %s, NOW())
                        ON CONFLICT (source_ref) DO UPDATE SET
                            text_sample = EXCLUDED.text_sample,
                            label = EXCLUDED.label,
                            score = EXCLUDED.score,
                            emotions = EXCLUDED.emotions,
                            note = EXCLUDED.note,
                            created_at = NOW()
                        """,
                        (t_sample[:1200], eff_label, float(eff_score), clean_emos, t_cat, f"thread:{tkey}", note_clean[:240]),
                    )
                except Exception:
                    pass

        return {
            "ok": True,
            "reset": False,
            "thread_key": tkey,
            "score": eff_score,
            "label": eff_label,
            "arc": eff_arc,
            "emotions": clean_emos,
            "manual_override": True,
            "manual_note": note_clean,
            "turns_updated": turns_updated,
            "learned_example_saved": len(t_sample) >= 4,
        }

    def override_sentiment_record(
        self,
        sentiment_id: int,
        *,
        label: str | None = None,
        score: float | None = None,
        emotions: Sequence[str] | None = None,
        manual_note: str = "",
        recompute_parent_thread: bool = True,
        reset: bool = False,
        include_vaults: bool = False,
    ) -> dict[str, Any]:
        """Manually override (or reset to auto) a single message/utterance sentiment record."""
        sid = int(sentiment_id)
        scope_guard = "TRUE" if include_vaults else "scope NOT LIKE 'PRIVATE:%%'"

        with self._tx() as cur:
            cur.execute(
                f"""
                SELECT sentiment_id, source_kind, source_id, thread_key, platform, chat_id, occurred_at, emotions
                FROM sentiment_records
                WHERE sentiment_id = %s AND {scope_guard}
                LIMIT 1
                """,
                (sid,),
            )
            row = cur.fetchone()
            if not row:
                raise ValueError("Nie znaleziono wpisu sentymentu (lub brak dostępu bez trybu Debug).")
            source_kind, source_id, tkey = str(row[1]), int(row[2]), (str(row[3]) if row[3] else None)
            platform, chat_id, occurred_at = str(row[4]), str(row[5] or ""), row[6]

            if reset:
                cur.execute(
                    """
                    UPDATE sentiment_records
                    SET manual_override = FALSE,
                        manual_note = '',
                        manual_updated_at = NULL
                    WHERE sentiment_id = %s
                    """,
                    (sid,),
                )
                canon_id = chat_id
                if tkey:
                    cur.execute("SELECT canonical_chat_id FROM sentiment_threads WHERE thread_key = %s", (tkey,))
                    cr = cur.fetchone()
                    if cr and cr[0]:
                        canon_id = str(cr[0])
                return {
                    "ok": True,
                    "reset": True,
                    "sentiment_id": sid,
                    "thread_key": tkey,
                    "source_kind": source_kind,
                    "source_id": source_id,
                    "platform": platform,
                    "canonical_chat_id": canon_id,
                    "occurred_at": occurred_at,
                }

            eff_label = (label or "").strip().lower()
            if eff_label not in ("positive", "neutral", "negative"):
                if score is not None:
                    sc_tmp = float(score)
                    eff_label = "positive" if sc_tmp >= 0.18 else ("negative" if sc_tmp <= -0.18 else "neutral")
                else:
                    raise ValueError("Nieprawidłowy sentyment (dozwolone: positive, neutral, negative).")

            if score is None:
                eff_score = 0.55 if eff_label == "positive" else (-0.55 if eff_label == "negative" else 0.0)
            else:
                eff_score = round(max(-1.0, min(1.0, float(score))), 4)
                if eff_label == "positive" and eff_score < 0.18:
                    eff_score = 0.25
                elif eff_label == "negative" and eff_score > -0.18:
                    eff_score = -0.25
                elif eff_label == "neutral" and abs(eff_score) >= 0.18:
                    eff_score = 0.0

            clean_emos = (
                [str(e).strip()[:40] for e in emotions if str(e).strip()][:3]
                if emotions is not None
                else list(row[7] or [])
            )
            note_clean = str(manual_note or "").strip()[:260]

            cur.execute(
                """
                UPDATE sentiment_records
                SET score = %s,
                    label = %s,
                    confidence = 1.0,
                    emotions = %s,
                    analyzer = 'manual',
                    manual_override = TRUE,
                    manual_note = %s,
                    manual_updated_at = NOW(),
                    analyzed_at = NOW()
                WHERE sentiment_id = %s
                """,
                (eff_score, eff_label, clean_emos, note_clean, sid),
            )

            parent_recomputed = False
            parent_thread_score: float | None = None
            parent_thread_label: str | None = None
            if recompute_parent_thread and tkey:
                cur.execute(
                    "SELECT manual_override FROM sentiment_threads WHERE thread_key = %s",
                    (tkey,),
                )
                pt = cur.fetchone()
                if pt and not bool(pt[0]):
                    cur.execute(
                        """
                        SELECT score, speaker_id, speaker_name
                        FROM sentiment_records
                        WHERE thread_key = %s
                        ORDER BY occurred_at ASC, source_id ASC
                        """,
                        (tkey,),
                    )
                    t_rows = cur.fetchall()
                    if t_rows:
                        scores = [float(x[0] or 0.0) for x in t_rows]
                        n_sc = len(scores)
                        if n_sc >= 2:
                            mid = max(1, n_sc // 2)
                            op_s = sum(scores[:mid]) / mid
                            cl_s = sum(scores[mid:]) / max(1, n_sc - mid)
                            new_th_sc = round(max(-1.0, min(1.0, 0.38 * op_s + 0.62 * cl_s)), 4)
                            delta = cl_s - op_s
                            if op_s <= -0.14 and cl_s >= 0.05 and delta >= 0.24:
                                new_arc = "resolution_positive"
                            elif cl_s <= -0.20 and delta <= -0.24:
                                new_arc = "escalation"
                            elif op_s >= 0.14 and cl_s >= 0.14:
                                new_arc = "sustained_positive"
                            elif op_s <= -0.16 and cl_s <= -0.16:
                                new_arc = "sustained_negative"
                            elif n_sc >= 3 and (max(scores) - min(scores)) >= 0.55:
                                new_arc = "mixed_dynamic"
                            else:
                                new_arc = "steady_neutral"
                        else:
                            op_s = cl_s = scores[0]
                            new_th_sc = round(scores[0], 4)
                            new_arc = "sustained_positive" if new_th_sc >= 0.18 else ("sustained_negative" if new_th_sc <= -0.18 else "steady_neutral")
                        new_th_lbl = "positive" if new_th_sc >= 0.18 else ("negative" if new_th_sc <= -0.18 else "neutral")

                        # Recompute participants averages
                        pmap: dict[str, dict[str, Any]] = {}
                        for sc_v, sp_id, sp_nm in t_rows:
                            pk = (str(sp_id or sp_nm or "?")).lower()
                            e = pmap.setdefault(pk, {"speaker_id": sp_id, "speaker_name": str(sp_nm or sp_id or "?"), "messages": 0, "sum": 0.0})
                            e["messages"] += 1
                            e["sum"] += float(sc_v or 0.0)
                        parts = [
                            {
                                "speaker_id": v["speaker_id"],
                                "speaker_name": v["speaker_name"],
                                "messages": v["messages"],
                                "avg_score": round(v["sum"] / max(1, v["messages"]), 3),
                            }
                            for v in sorted(pmap.values(), key=lambda x: x["messages"], reverse=True)
                        ]
                        cur.execute(
                            """
                            UPDATE sentiment_threads
                            SET score = %s,
                                label = %s,
                                opening_score = %s,
                                closing_score = %s,
                                arc = %s,
                                participants = %s::jsonb,
                                analyzed_at = NOW()
                            WHERE thread_key = %s
                            """,
                            (new_th_sc, new_th_lbl, round(op_s, 4), round(cl_s, 4), new_arc, json.dumps(parts, ensure_ascii=False), tkey),
                        )
                        parent_recomputed = True
                        parent_thread_score = new_th_sc
                        parent_thread_label = new_th_lbl

            cur.execute(
                "SELECT excerpt, category FROM sentiment_records WHERE sentiment_id = %s",
                (sid,),
            )
            r_meta = cur.fetchone()
            r_sample = str(r_meta[0] or "").strip() if r_meta else ""
            r_cat = str(r_meta[1] or "all").strip() if r_meta else "all"
            if len(r_sample) >= 4:
                try:
                    cur.execute(
                        """
                        INSERT INTO sentiment_training_examples (
                            text_sample, label, score, emotions, category, source, source_ref, note, created_at
                        ) VALUES (%s, %s, %s, %s, %s, 'record_override', %s, %s, NOW())
                        ON CONFLICT (source_ref) DO UPDATE SET
                            text_sample = EXCLUDED.text_sample,
                            label = EXCLUDED.label,
                            score = EXCLUDED.score,
                            emotions = EXCLUDED.emotions,
                            note = EXCLUDED.note,
                            created_at = NOW()
                        """,
                        (r_sample[:1200], eff_label, float(eff_score), clean_emos, r_cat, f"record:{sid}", note_clean[:240]),
                    )
                except Exception:
                    pass

        return {
            "ok": True,
            "reset": False,
            "sentiment_id": sid,
            "thread_key": tkey,
            "score": eff_score,
            "label": eff_label,
            "emotions": clean_emos,
            "manual_override": True,
            "manual_note": note_clean,
            "parent_recomputed": parent_recomputed,
            "parent_thread_score": parent_thread_score,
            "parent_thread_label": parent_thread_label,
            "learned_example_saved": len(r_sample) >= 4,
        }

    # ------------------------------------------------------------------
    # Sentiment Adaptive Learning Examples CRUD
    # ------------------------------------------------------------------

    def list_sentiment_training_examples(
        self,
        *,
        q: str = "",
        label: str = "",
        limit: int = 200,
    ) -> dict[str, Any]:
        lim = max(10, min(500, int(limit)))
        clauses = ["TRUE"]
        params: list[Any] = []
        if q.strip():
            like = f"%{q.strip()}%"
            clauses.append("(text_sample ILIKE %s OR note ILIKE %s OR source ILIKE %s)")
            params.extend([like, like, like])
        lbl_vals = [x.strip().lower() for x in (label or "").split(",") if x.strip().lower() in ("positive", "neutral", "negative")]
        if lbl_vals:
            clauses.append("label = ANY(%s)")
            params.append(lbl_vals)
        with self._tx() as cur:
            cur.execute("SELECT label, COUNT(*) FROM sentiment_training_examples GROUP BY label")
            by_label = {str(r[0]): int(r[1]) for r in cur.fetchall()}
            cur.execute(
                f"""
                SELECT example_id, text_sample, label, score, emotions, category, source, source_ref, note, created_at
                FROM sentiment_training_examples
                WHERE {' AND '.join(clauses)}
                ORDER BY created_at DESC, example_id DESC
                LIMIT %s
                """,
                tuple(params) + (lim,),
            )
            items = [
                {
                    "example_id": int(r[0]),
                    "text_sample": str(r[1] or ""),
                    "label": str(r[2] or "neutral"),
                    "score": round(float(r[3] or 0.0), 3),
                    "emotions": list(r[4] or []),
                    "category": str(r[5] or "all"),
                    "source": str(r[6] or "manual"),
                    "source_ref": str(r[7]) if r[7] else None,
                    "note": str(r[8] or ""),
                    "created_at": r[9].isoformat() if r[9] else None,
                }
                for r in cur.fetchall()
            ]
        return {
            "total": sum(by_label.values()),
            "by_label": {
                "positive": by_label.get("positive", 0),
                "neutral": by_label.get("neutral", 0),
                "negative": by_label.get("negative", 0),
            },
            "items": items,
        }

    def upsert_sentiment_training_example(
        self,
        *,
        text_sample: str,
        label: str,
        score: float | None = None,
        emotions: Sequence[str] | None = None,
        category: str = "all",
        source: str = "manual",
        source_ref: str | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        txt = re.sub(r"\s+", " ", (text_sample or "")).strip()
        if len(txt) < 3:
            raise ValueError("Przykładowy tekst do nauki sentymentu musi mieć co najmniej 3 znaki")
        lbl = (label or "").strip().lower()
        if lbl not in ("positive", "neutral", "negative"):
            raise ValueError("Etykieta musi być jedną z: positive, neutral, negative")
        if score is None:
            eff_score = 0.65 if lbl == "positive" else (-0.65 if lbl == "negative" else 0.0)
        else:
            eff_score = max(-1.0, min(1.0, float(score)))
        clean_emos = [str(e).strip() for e in (emotions or []) if str(e).strip()][:3]
        ref = (source_ref or "").strip() or None
        with self._tx() as cur:
            if ref:
                cur.execute(
                    """
                    INSERT INTO sentiment_training_examples (
                        text_sample, label, score, emotions, category, source, source_ref, note, created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW())
                    ON CONFLICT (source_ref) DO UPDATE SET
                        text_sample = EXCLUDED.text_sample,
                        label = EXCLUDED.label,
                        score = EXCLUDED.score,
                        emotions = EXCLUDED.emotions,
                        note = EXCLUDED.note,
                        created_at = NOW()
                    RETURNING example_id, created_at
                    """,
                    (txt[:1200], lbl, eff_score, clean_emos, (category or "all")[:32], (source or "manual")[:32], ref, (note or "")[:240]),
                )
            else:
                cur.execute(
                    """
                    INSERT INTO sentiment_training_examples (
                        text_sample, label, score, emotions, category, source, source_ref, note, created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, NULL, %s, NOW())
                    RETURNING example_id, created_at
                    """,
                    (txt[:1200], lbl, eff_score, clean_emos, (category or "all")[:32], (source or "manual")[:32], (note or "")[:240]),
                )
            row = cur.fetchone()
        return {
            "ok": True,
            "example_id": int(row[0]),
            "text_sample": txt[:1200],
            "label": lbl,
            "score": round(eff_score, 3),
            "emotions": clean_emos,
            "source": (source or "manual")[:32],
            "source_ref": ref,
            "note": (note or "")[:240],
            "created_at": row[1].isoformat() if row and row[1] else None,
        }

    def delete_sentiment_training_example(
        self,
        *,
        example_id: int | None = None,
        source_ref: str | None = None,
    ) -> dict[str, Any]:
        with self._tx() as cur:
            if example_id is not None:
                cur.execute("DELETE FROM sentiment_training_examples WHERE example_id = %s", (int(example_id),))
            elif source_ref:
                cur.execute("DELETE FROM sentiment_training_examples WHERE source_ref = %s", (str(source_ref).strip(),))
            else:
                raise ValueError("Wymagane example_id lub source_ref")
            removed = int(cur.rowcount)
        return {"ok": True, "removed": removed}

    def sync_sentiment_training_from_overrides(self, *, include_vaults: bool = True) -> dict[str, Any]:
        """Import all existing manual_override=TRUE threads and records into `sentiment_training_examples`."""
        scope_sql = "TRUE" if include_vaults else "scope NOT LIKE 'PRIVATE:%%'"
        synced_threads = 0
        synced_records = 0
        with self._tx() as cur:
            cur.execute(
                f"""
                SELECT thread_key, COALESCE(NULLIF(dialogue_preview, ''), topic), label, score, emotions, category, manual_note
                FROM sentiment_threads
                WHERE manual_override = TRUE AND {scope_sql}
                ORDER BY COALESCE(manual_updated_at, analyzed_at) DESC
                LIMIT 300
                """
            )
            for tkey, txt, lbl, sc, emos, cat, note in cur.fetchall():
                s = re.sub(r"\s+", " ", str(txt or "")).strip()
                if len(s) < 4:
                    continue
                cur.execute(
                    """
                    INSERT INTO sentiment_training_examples (
                        text_sample, label, score, emotions, category, source, source_ref, note, created_at
                    ) VALUES (%s, %s, %s, %s, %s, 'thread_override', %s, %s, NOW())
                    ON CONFLICT (source_ref) DO UPDATE SET
                        text_sample = EXCLUDED.text_sample,
                        label = EXCLUDED.label,
                        score = EXCLUDED.score,
                        emotions = EXCLUDED.emotions,
                        note = EXCLUDED.note
                    """,
                    (s[:1200], str(lbl), float(sc or 0.0), list(emos or []), str(cat or "all"), f"thread:{tkey}", str(note or "")[:240]),
                )
                synced_threads += 1
            cur.execute(
                f"""
                SELECT sentiment_id, excerpt, label, score, emotions, category, manual_note
                FROM sentiment_records
                WHERE manual_override = TRUE AND {scope_sql}
                ORDER BY COALESCE(manual_updated_at, analyzed_at) DESC
                LIMIT 300
                """
            )
            for sid, txt, lbl, sc, emos, cat, note in cur.fetchall():
                s = re.sub(r"\s+", " ", str(txt or "")).strip()
                if len(s) < 4:
                    continue
                cur.execute(
                    """
                    INSERT INTO sentiment_training_examples (
                        text_sample, label, score, emotions, category, source, source_ref, note, created_at
                    ) VALUES (%s, %s, %s, %s, %s, 'record_override', %s, %s, NOW())
                    ON CONFLICT (source_ref) DO UPDATE SET
                        text_sample = EXCLUDED.text_sample,
                        label = EXCLUDED.label,
                        score = EXCLUDED.score,
                        emotions = EXCLUDED.emotions,
                        note = EXCLUDED.note
                    """,
                    (s[:1200], str(lbl), float(sc or 0.0), list(emos or []), str(cat or "all"), f"record:{sid}", str(note or "")[:240]),
                )
                synced_records += 1
        return {"ok": True, "synced_threads": synced_threads, "synced_records": synced_records, "total_synced": synced_threads + synced_records}

    # ------------------------------------------------------------------
    # Receipt product classifier training catalog (manual + batched Gemini)
    # ------------------------------------------------------------------

    def upsert_product_category_examples(self, rows: Sequence[Mapping[str, Any]]) -> int:
        """Upsert learned receipt product categories; manual corrections always take precedence over Gemini."""
        if not rows:
            return 0
        saved = 0
        with self._tx() as cur:
            for r in rows:
                norm = str(r.get("norm_name") or "").strip()
                cat = str(r.get("category") or "").strip().lower()
                if not norm or not cat:
                    continue
                src = str(r.get("source") or "gemini").strip().lower()
                if src not in ("manual", "gemini", "seed"):
                    src = "gemini"
                raw_name = str(r.get("sample_raw_name") or norm).strip()[:240]
                merch = str(r.get("sample_merchant") or "").strip()[:120]
                conf = float(r.get("confidence") if r.get("confidence") is not None else (1.0 if src == "manual" else 0.92))
                model_name = str(r.get("model_name") or "").strip()[:120]
                seen = max(1, int(r.get("seen_count") or 1))
                cur.execute(
                    """
                    INSERT INTO product_category_examples (
                        norm_name, sample_raw_name, sample_merchant, category,
                        source, confidence, model_name, seen_count, updated_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW())
                    ON CONFLICT (norm_name) DO UPDATE SET
                        sample_raw_name = CASE
                            WHEN EXCLUDED.sample_raw_name <> '' THEN EXCLUDED.sample_raw_name
                            ELSE product_category_examples.sample_raw_name
                        END,
                        sample_merchant = CASE
                            WHEN EXCLUDED.sample_merchant <> '' THEN EXCLUDED.sample_merchant
                            ELSE product_category_examples.sample_merchant
                        END,
                        category = CASE
                            WHEN product_category_examples.source = 'manual' AND EXCLUDED.source <> 'manual'
                                THEN product_category_examples.category
                            ELSE EXCLUDED.category
                        END,
                        source = CASE
                            WHEN product_category_examples.source = 'manual' AND EXCLUDED.source <> 'manual'
                                THEN product_category_examples.source
                            ELSE EXCLUDED.source
                        END,
                        confidence = CASE
                            WHEN product_category_examples.source = 'manual' AND EXCLUDED.source <> 'manual'
                                THEN product_category_examples.confidence
                            ELSE EXCLUDED.confidence
                        END,
                        model_name = CASE
                            WHEN product_category_examples.source = 'manual' AND EXCLUDED.source <> 'manual'
                                THEN product_category_examples.model_name
                            ELSE EXCLUDED.model_name
                        END,
                        seen_count = GREATEST(product_category_examples.seen_count, EXCLUDED.seen_count),
                        updated_at = NOW()
                    """,
                    (norm, raw_name, merch, cat, src, conf, model_name, seen),
                )
                saved += 1
        return saved

    def load_product_category_examples(self, *, limit: int = 30000) -> list[dict[str, Any]]:
        lim = max(1, min(50000, int(limit or 30000)))
        with self._tx() as cur:
            cur.execute(
                """
                SELECT norm_name, sample_raw_name, sample_merchant, category,
                       source, confidence, model_name, seen_count, created_at, updated_at
                FROM product_category_examples
                ORDER BY CASE WHEN source = 'manual' THEN 0 ELSE 1 END, seen_count DESC, updated_at DESC
                LIMIT %s
                """,
                (lim,),
            )
            rows = cur.fetchall()
        return [
            {
                "norm_name": str(r[0]),
                "sample_raw_name": str(r[1] or r[0]),
                "sample_merchant": str(r[2] or ""),
                "category": str(r[3]),
                "source": str(r[4] or "gemini"),
                "confidence": float(r[5] or 0.92),
                "model_name": str(r[6] or ""),
                "seen_count": int(r[7] or 1),
                "created_at": r[8].isoformat() if r[8] else None,
                "updated_at": r[9].isoformat() if r[9] else None,
            }
            for r in rows
        ]

    def list_product_category_examples(
        self,
        *,
        q: str = "",
        category: str = "",
        source: str = "",
        merchant: str = "",
        date_from: str = "",
        date_to: str = "",
        sort: str = "",
        limit: int = 80,
        offset: int = 0,
    ) -> dict[str, Any]:
        lim = max(1, min(300, int(limit or 80)))
        off = max(0, int(offset or 0))
        sort_map = {
            "name_asc": "LOWER(COALESCE(sample_raw_name, norm_name)) ASC, norm_name ASC",
            "name_desc": "LOWER(COALESCE(sample_raw_name, norm_name)) DESC, norm_name DESC",
            "merchant_asc": "LOWER(COALESCE(sample_merchant, '')) ASC, seen_count DESC",
            "merchant_desc": "LOWER(COALESCE(sample_merchant, '')) DESC, seen_count DESC",
            "seen_asc": "seen_count ASC, updated_at DESC",
            "seen_desc": "seen_count DESC, updated_at DESC",
            "updated_asc": "updated_at ASC NULLS LAST, seen_count DESC",
            "updated_desc": "updated_at DESC NULLS LAST, seen_count DESC",
            "category_asc": "LOWER(category) ASC, seen_count DESC",
            "category_desc": "LOWER(category) DESC, seen_count DESC",
        }
        order_sql = sort_map.get(
            (sort or "").strip().lower(),
            "CASE WHEN source = 'manual' THEN 0 ELSE 1 END, seen_count DESC, updated_at DESC",
        )
        clauses: list[str] = []
        params: list[Any] = []
        if (q or "").strip():
            like = f"%{q.strip()}%"
            clauses.append("(norm_name ILIKE %s OR sample_raw_name ILIKE %s OR sample_merchant ILIKE %s)")
            params.extend([like, like, like])
        cat_vals = [x.strip().lower() for x in (category or "").split(",") if x.strip() and x.strip().lower() != "all"]
        if cat_vals:
            clauses.append("category = ANY(%s)")
            params.append(cat_vals)
        src_vals = [x.strip().lower() for x in (source or "").split(",") if x.strip().lower() in ("manual", "gemini", "seed")]
        if src_vals:
            clauses.append("source = ANY(%s)")
            params.append(src_vals)
        if (merchant or "").strip():
            clauses.append("sample_merchant ILIKE %s")
            params.append(f"%{merchant.strip()}%")
        if (date_from or "").strip():
            clauses.append("updated_at::date >= %s::date")
            params.append(date_from.strip()[:10])
        if (date_to or "").strip():
            clauses.append("updated_at::date <= %s::date")
            params.append(date_to.strip()[:10])
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._tx() as cur:
            cur.execute(f"SELECT COUNT(*) FROM product_category_examples {where_sql}", tuple(params))
            total = int(cur.fetchone()[0] or 0)
            cur.execute(
                f"""
                SELECT norm_name, sample_raw_name, sample_merchant, category,
                       source, confidence, model_name, seen_count, updated_at
                FROM product_category_examples
                {where_sql}
                ORDER BY {order_sql}
                LIMIT %s OFFSET %s
                """,
                (*params, lim, off),
            )
            rows = cur.fetchall()
            cur.execute("SELECT source, COUNT(*) FROM product_category_examples GROUP BY source")
            by_source = {str(r[0]): int(r[1]) for r in cur.fetchall()}
        items = [
            {
                "norm_name": str(r[0]),
                "sample_raw_name": str(r[1] or r[0]),
                "sample_merchant": str(r[2] or ""),
                "category": str(r[3]),
                "source": str(r[4] or "gemini"),
                "confidence": float(r[5] or 0.92),
                "model_name": str(r[6] or ""),
                "seen_count": int(r[7] or 1),
                "updated_at": r[8].isoformat() if r[8] else None,
            }
            for r in rows
        ]
        return {
            "items": items,
            "total": total,
            "limit": lim,
            "offset": off,
            "has_more": (off + len(items)) < total,
            "by_source": by_source,
        }

    def delete_product_category_example(self, norm_name: str) -> bool:
        key = str(norm_name or "").strip()
        if not key:
            return False
        with self._tx() as cur:
            cur.execute("DELETE FROM product_category_examples WHERE norm_name = %s", (key,))
            return cur.rowcount > 0

    def bulk_update_product_category_examples(
        self,
        norm_names: Sequence[str],
        *,
        action: str,
        category: str = "",
    ) -> dict[str, Any]:
        keys = [str(k).strip() for k in (norm_names or []) if str(k).strip()]
        if not keys:
            return {"ok": True, "action": action, "changed": 0}
        act = (action or "").strip().lower()
        with self._tx() as cur:
            if act == "delete":
                cur.execute("DELETE FROM product_category_examples WHERE norm_name = ANY(%s)", (keys,))
                changed = int(cur.rowcount or 0)
            elif act == "set_category":
                if not category:
                    raise ValueError("Wymagana docelowa kategoria")
                cur.execute(
                    """
                    UPDATE product_category_examples
                    SET category = %s, source = 'manual', confidence = 1.0, model_name = 'manual', updated_at = NOW()
                    WHERE norm_name = ANY(%s)
                    """,
                    (category.strip().lower(), keys),
                )
                changed = int(cur.rowcount or 0)
            elif act == "mark_manual":
                cur.execute(
                    """
                    UPDATE product_category_examples
                    SET source = 'manual', confidence = 1.0, model_name = 'manual', updated_at = NOW()
                    WHERE norm_name = ANY(%s)
                    """,
                    (keys,),
                )
                changed = int(cur.rowcount or 0)
            else:
                raise ValueError(f"Nieznana akcja masowa: {action!r}")
        return {"ok": True, "action": act, "changed": changed}

    def save_sentiment_report(
        self,
        *,
        filter_key: str,
        category: str,
        platform: str | None,
        chat_id: str | None,
        speaker_id: str | None,
        days: int,
        scope: str,
        avg_score: float,
        report: Mapping[str, Any],
    ) -> dict[str, Any]:
        with self._tx() as cur:
            cur.execute(
                """
                INSERT INTO sentiment_reports (
                    filter_key, category, platform, chat_id, speaker_id, days, scope,
                    sample_count, avg_score, headline, atmosphere_label, narrative,
                    highlights_pos, tension_sources, dynamics, recommendations, model_used
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s,
                    %s::jsonb, %s::jsonb, %s, %s::jsonb, %s
                )
                RETURNING report_id, created_at
                """,
                (
                    str(filter_key),
                    str(category or "all"),
                    platform or None,
                    chat_id or None,
                    speaker_id or None,
                    int(days or 0),
                    str(scope or "HOUSEHOLD"),
                    int(report.get("sample_count") or 0),
                    float(avg_score or 0.0),
                    str(report.get("headline") or ""),
                    str(report.get("atmosphere_label") or ""),
                    str(report.get("narrative") or ""),
                    json.dumps(list(report.get("highlights_positive") or []), ensure_ascii=False),
                    json.dumps(list(report.get("tension_sources") or []), ensure_ascii=False),
                    str(report.get("dynamics") or ""),
                    json.dumps(list(report.get("recommendations") or []), ensure_ascii=False),
                    str(report.get("model_used") or "gemma-4-12b"),
                ),
            )
            rid, created_at = cur.fetchone()
        return {
            **dict(report),
            "report_id": int(rid),
            "created_at": created_at.isoformat() if created_at else None,
        }

    def load_latest_sentiment_report(self, filter_key: str) -> dict[str, Any] | None:
        with self._tx() as cur:
            cur.execute(
                """
                SELECT report_id, sample_count, avg_score, headline, atmosphere_label, narrative,
                       highlights_pos, tension_sources, dynamics, recommendations, model_used, created_at
                FROM sentiment_reports
                WHERE filter_key = %s
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (str(filter_key),),
            )
            r = cur.fetchone()
        if not r:
            return None
        return {
            "report_id": int(r[0]),
            "sample_count": int(r[1] or 0),
            "avg_score": round(float(r[2] or 0.0), 3),
            "headline": str(r[3] or ""),
            "atmosphere_label": str(r[4] or ""),
            "narrative": str(r[5] or ""),
            "highlights_positive": list(r[6] or []),
            "tension_sources": list(r[7] or []),
            "dynamics": str(r[8] or ""),
            "recommendations": list(r[9] or []),
            "model_used": str(r[10] or "gemma-4-12b"),
            "created_at": r[11].isoformat() if r[11] else None,
        }

    # ------------------------------------------------------------------
    # Multi-Calendar Integrations (Google Calendar R/W + ICS feeds)
    # ------------------------------------------------------------------

    @staticmethod
    def _redact_calendar_credentials(raw_json: str, auth_type: str) -> dict[str, Any]:
        try:
            creds = json.loads(raw_json or "{}")
            if not isinstance(creds, dict):
                creds = {}
        except Exception:
            creds = {}
        cid = str(creds.get("client_id") or "")
        cid_masked = (cid[:10] + "…" + cid[-14:]) if len(cid) > 28 else cid
        return {
            "auth_type": auth_type,
            "client_id_masked": cid_masked,
            "has_client_secret": bool(creds.get("client_secret")),
            "has_refresh_token": bool(creds.get("refresh_token")),
            "has_access_token": bool(creds.get("access_token")),
            "has_service_key": bool(creds.get("private_key") and creds.get("client_email")),
            "service_email": str(creds.get("client_email") or ""),
            "redirect_uri": str(creds.get("redirect_uri") or ""),
            "token_expiry": creds.get("token_expiry"),
            "scope_rw": bool(creds.get("read_write", True)),
        }

    def list_calendar_accounts(self, *, include_secrets: bool = False) -> list[dict[str, Any]]:
        with self._tx() as cur:
            cur.execute(
                """
                SELECT a.account_id, a.provider, a.auth_type, a.label, a.owner_id, a.email,
                       a.credentials_json, a.status, a.last_error, a.last_sync_at, a.created_at, a.updated_at,
                       (SELECT COUNT(*) FROM calendar_sources s WHERE s.account_id = a.account_id) AS cal_cnt
                FROM calendar_accounts a
                ORDER BY a.account_id ASC
                """
            )
            rows = cur.fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            raw_json = str(r[6] or "{}")
            auth_type = str(r[2] or "oauth2")
            rec: dict[str, Any] = {
                "account_id": int(r[0]),
                "provider": str(r[1] or "google"),
                "auth_type": auth_type,
                "label": str(r[3] or ""),
                "owner_id": str(r[4] or "household"),
                "email": str(r[5] or ""),
                "status": str(r[7] or "pending"),
                "last_error": str(r[8] or ""),
                "last_sync_at": r[9].isoformat() if r[9] else None,
                "created_at": r[10].isoformat() if r[10] else None,
                "updated_at": r[11].isoformat() if r[11] else None,
                "calendars_count": int(r[12] or 0),
                "credentials_meta": self._redact_calendar_credentials(raw_json, auth_type),
            }
            if include_secrets:
                try:
                    rec["credentials"] = json.loads(raw_json) if raw_json else {}
                except Exception:
                    rec["credentials"] = {}
            out.append(rec)
        return out

    def get_calendar_account(self, account_id: int, *, include_secrets: bool = False) -> dict[str, Any] | None:
        for acc in self.list_calendar_accounts(include_secrets=include_secrets):
            if acc["account_id"] == int(account_id):
                return acc
        return None

    def upsert_calendar_account(
        self,
        *,
        account_id: int | None = None,
        provider: str = "google",
        auth_type: str = "oauth2",
        label: str,
        owner_id: str = "household",
        email: str = "",
        credentials: Mapping[str, Any] | None = None,
        status: str | None = None,
        last_error: str | None = None,
    ) -> dict[str, Any]:
        prov = (provider or "google").strip().lower()
        if prov != "google":
            raise ValueError(f"Nieobsługiwany dostawca konta kalendarza: {provider!r}")
        atype = (auth_type or "oauth2").strip().lower()
        if atype not in ("oauth2", "service_account"):
            raise ValueError("Typ autoryzacji musi być 'oauth2' lub 'service_account'")
        own = (owner_id or "household").strip().lower()
        if own not in ("household", "przemek", "marta"):
            own = "household"
        lbl = (label or "").strip() or (email.strip() if email else "Konto Google")

        with self._tx() as cur:
            if account_id is not None:
                cur.execute(
                    "SELECT credentials_json, email, status, last_error FROM calendar_accounts WHERE account_id = %s",
                    (int(account_id),),
                )
                prev = cur.fetchone()
                if prev is None:
                    raise ValueError(f"Nie znaleziono konta kalendarza #{account_id}")
                try:
                    merged_creds = json.loads(prev[0] or "{}")
                    if not isinstance(merged_creds, dict):
                        merged_creds = {}
                except Exception:
                    merged_creds = {}
                if credentials:
                    for k, v in dict(credentials).items():
                        if v is not None and v != "":
                            merged_creds[k] = v
                eff_email = (email or "").strip() or str(prev[1] or "")
                eff_status = status if status in ("pending", "connected", "error") else str(prev[2] or "pending")
                eff_err = last_error if last_error is not None else str(prev[3] or "")
                cur.execute(
                    """
                    UPDATE calendar_accounts
                    SET auth_type = %s, label = %s, owner_id = %s, email = %s,
                        credentials_json = %s, status = %s, last_error = %s, updated_at = NOW()
                    WHERE account_id = %s
                    RETURNING account_id
                    """,
                    (
                        atype,
                        lbl[:120],
                        own,
                        eff_email[:200],
                        json.dumps(merged_creds, ensure_ascii=False),
                        eff_status,
                        eff_err[:400],
                        int(account_id),
                    ),
                )
                aid = int(cur.fetchone()[0])
            else:
                creds_dict = dict(credentials or {})
                eff_status = status if status in ("pending", "connected", "error") else "pending"
                cur.execute(
                    """
                    INSERT INTO calendar_accounts (
                        provider, auth_type, label, owner_id, email, credentials_json, status, last_error
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING account_id
                    """,
                    (
                        prov,
                        atype,
                        lbl[:120],
                        own,
                        (email or "").strip()[:200],
                        json.dumps(creds_dict, ensure_ascii=False),
                        eff_status,
                        (last_error or "")[:400],
                    ),
                )
                aid = int(cur.fetchone()[0])
        acc = self.get_calendar_account(aid, include_secrets=False)
        assert acc is not None
        return acc

    def update_calendar_account_tokens(
        self,
        account_id: int,
        *,
        credentials: Mapping[str, Any],
        email: str | None = None,
        status: str = "connected",
        last_error: str = "",
    ) -> dict[str, Any]:
        with self._tx() as cur:
            cur.execute("SELECT credentials_json, email FROM calendar_accounts WHERE account_id = %s", (int(account_id),))
            prev = cur.fetchone()
            if prev is None:
                raise ValueError(f"Nie znaleziono konta kalendarza #{account_id}")
            try:
                merged = json.loads(prev[0] or "{}")
                if not isinstance(merged, dict):
                    merged = {}
            except Exception:
                merged = {}
            for k, v in dict(credentials).items():
                if v is not None:
                    merged[k] = v
            eff_email = (email or "").strip() or str(prev[1] or "")
            eff_status = status if status in ("pending", "connected", "error") else "connected"
            cur.execute(
                """
                UPDATE calendar_accounts
                SET credentials_json = %s, email = %s, status = %s, last_error = %s,
                    last_sync_at = NOW(), updated_at = NOW()
                WHERE account_id = %s
                """,
                (json.dumps(merged, ensure_ascii=False), eff_email[:200], eff_status, (last_error or "")[:400], int(account_id)),
            )
        acc = self.get_calendar_account(int(account_id), include_secrets=False)
        assert acc is not None
        return acc

    # ------------------------------------------------------------------
    # E-Receipt Provider Accounts (Lidl Plus / Moja Biedronka / Rossmann PL)
    # ------------------------------------------------------------------

    @staticmethod
    def _redact_receipt_credentials(raw_json: str, auth_mode: str) -> dict[str, Any]:
        try:
            data = json.loads(raw_json or "{}")
            if not isinstance(data, dict):
                data = {}
        except Exception:
            data = {}
        raw_pending = data.get("pending_forecasts") if isinstance(data.get("pending_forecasts"), list) else []
        pending_clean: list[dict[str, Any]] = [
            {
                "external_key": str(p.get("external_key") or ""),
                "document_number": str(p.get("document_number") or ""),
                "bundle_number": str(p.get("bundle_number") or ""),
                "installment_index": p.get("installment_index"),
                "installments_total": p.get("installments_total"),
                "due_date": str(p.get("due_date") or "")[:10] or None,
                "period_start": str(p.get("period_start") or "")[:10] or None,
                "period_end": str(p.get("period_end") or "")[:10] or None,
                "issue_date": str(p.get("issue_date") or "")[:10] or None,
                "amount": round(float(p.get("amount") or 0.0), 2),
                "currency": str(p.get("currency") or "PLN"),
                "wear_kwh": p.get("wear_kwh"),
                "wear_m3": p.get("wear_m3"),
                "agreement_number": str(p.get("agreement_number") or ""),
                "ppe_number": str(p.get("ppe_number") or ""),
                "ppe_address": str(p.get("ppe_address") or ""),
                "title": str(p.get("title") or ""),
                "kind_label": str(p.get("kind_label") or "Prognoza"),
                "utility_type": str(p.get("utility_type") or ""),
                "provider": str(p.get("provider") or ""),
                "linked_recurring_id": p.get("linked_recurring_id"),
            }
            for p in raw_pending
            if isinstance(p, Mapping) and (p.get("external_key") or p.get("document_number"))
        ]
        ka_iv_raw = data.get("keepalive_interval_minutes")
        try:
            ka_iv = max(5, min(60, int(ka_iv_raw))) if ka_iv_raw not in (None, "") else 10
        except (TypeError, ValueError):
            ka_iv = 10
        sess_exp_ts = int(data.get("expires_at") or 0) or None
        if not sess_exp_ts and isinstance(data.get("cookies"), list):
            for ck in data["cookies"]:
                if isinstance(ck, Mapping) and str(ck.get("name") or "").upper() in ("KEYCLOAK_SESSION", "KEYCLOAK_IDENTITY") and ck.get("expires"):
                    try:
                        cand_ts = int(ck["expires"])
                        if cand_ts > 0:
                            sess_exp_ts = cand_ts
                            break
                    except (TypeError, ValueError):
                        pass
        sess_exp_iso: str | None = None
        if sess_exp_ts:
            try:
                sess_exp_iso = dt.datetime.fromtimestamp(sess_exp_ts, tz=dt.timezone.utc).isoformat()
            except (OverflowError, OSError, ValueError):
                sess_exp_iso = None
        return {
            "auth_mode": auth_mode,
            "has_refresh_token": bool(str(data.get("refresh_token") or "").strip()),
            "has_access_token": bool(str(data.get("access_token") or "").strip()),
            "has_automatic_login_token": bool(str(data.get("automatic_login_token") or "").strip()),
            "has_cookies": bool(isinstance(data.get("cookies"), list) and data.get("cookies")),
            "has_cookie": bool(str(data.get("cookie") or "").strip()),
            "username": str(data.get("username") or ""),
            "auth_method": str(data.get("auth_method") or ""),
            "linked_recurring_id": int(data["linked_recurring_id"]) if str(data.get("linked_recurring_id") or "").isdigit() and int(data["linked_recurring_id"]) > 0 else None,
            "agreement_number": str(data.get("agreement_number") or ""),
            "client_number": str(data.get("client_number") or ""),
            "ppe_number": str(data.get("ppe_number") or ""),
            "ppe_numbers": [str(x) for x in (data.get("ppe_numbers") or []) if str(x).strip()] if isinstance(data.get("ppe_numbers"), list) else [],
            "include_forecasts": bool(data.get("include_forecasts", True)),
            "auto_book_prepaid_forecasts": bool(data.get("auto_book_prepaid_forecasts", True)),
            "session_keepalive_enabled": bool(data.get("session_keepalive_enabled", True)),
            "keepalive_interval_minutes": ka_iv,
            "last_keepalive_at": str(data.get("last_keepalive_at") or "").strip() or None,
            "last_keepalive_status": str(data.get("last_keepalive_status") or "").strip(),
            "last_keepalive_error": str(data.get("last_keepalive_error") or "").strip()[:220],
            "keepalive_ok_streak": int(data.get("keepalive_ok_streak") or 0),
            "session_expires_hint": sess_exp_iso,
            "pending_forecasts": pending_clean,
            "pending_forecasts_count": len(pending_clean),
            "pending_forecasts_total_pln": round(sum(float(p["amount"]) for p in pending_clean), 2),
            "has_password": bool(str(data.get("password") or "").strip()),
            "expires_at": int(data.get("expires_at") or 0) or None,
            "app_version": str(data.get("app_version") or ""),
            "api_base_url": str(data.get("api_base_url") or ""),
            "receipts_endpoint": str(data.get("receipts_endpoint") or ""),
            "imap_host": str(data.get("imap_host") or ""),
            "imap_port": int(data.get("imap_port") or 993) if data.get("imap_host") else None,
            "imap_user": str(data.get("imap_user") or ""),
            "imap_folder": str(data.get("imap_folder") or "INBOX") if data.get("imap_host") else "",
            "has_imap_password": bool(str(data.get("imap_password") or "").strip()),
        }

    def list_receipt_provider_accounts(
        self,
        *,
        enabled_only: bool = False,
        provider: str = "",
        include_secrets: bool = False,
    ) -> list[dict[str, Any]]:
        conds: list[str] = []
        params: list[Any] = []
        if enabled_only:
            conds.append("enabled = TRUE")
        if provider and provider.strip().lower() in ("lidl", "biedronka", "rossmann", "myorlen", "tauron"):
            conds.append("provider = %s")
            params.append(provider.strip().lower())
        where_sql = f"WHERE {' AND '.join(conds)}" if conds else ""
        with self._tx() as cur:
            cur.execute(
                f"""
                SELECT account_id, provider, label, owner_id, default_scope, default_beneficiary,
                       country, language, auth_mode, credentials_json, enabled,
                       auto_sync_interval_minutes, auto_mark_shopping, status, last_error,
                       last_sync_at, receipts_synced_count, created_at, updated_at
                FROM receipt_provider_accounts
                {where_sql}
                ORDER BY account_id ASC
                """,
                tuple(params),
            )
            rows = cur.fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            raw_json = str(r[9] or "{}")
            amode = str(r[8] or "oauth_token")
            rec: dict[str, Any] = {
                "account_id": int(r[0]),
                "provider": str(r[1] or "lidl"),
                "label": str(r[2] or ""),
                "owner_id": str(r[3] or "przemek"),
                "default_scope": str(r[4] or "HOUSEHOLD"),
                "default_beneficiary": str(r[5] or "wspolne"),
                "country": str(r[6] or "PL"),
                "language": str(r[7] or "pl"),
                "auth_mode": amode,
                "enabled": bool(r[10]),
                "auto_sync_interval_minutes": int(r[11] or 60),
                "auto_mark_shopping": bool(r[12]),
                "status": str(r[13] or "pending"),
                "last_error": str(r[14] or ""),
                "last_sync_at": r[15].isoformat() if r[15] else None,
                "receipts_synced_count": int(r[16] or 0),
                "created_at": r[17].isoformat() if r[17] else None,
                "updated_at": r[18].isoformat() if r[18] else None,
                "credentials_meta": self._redact_receipt_credentials(raw_json, amode),
            }
            if include_secrets:
                try:
                    rec["credentials"] = json.loads(raw_json) if raw_json else {}
                except Exception:
                    rec["credentials"] = {}
            out.append(rec)
        return out

    def get_receipt_provider_account(self, account_id: int, *, include_secrets: bool = False) -> dict[str, Any] | None:
        for acc in self.list_receipt_provider_accounts(include_secrets=include_secrets):
            if acc["account_id"] == int(account_id):
                return acc
        return None

    def upsert_receipt_provider_account(
        self,
        *,
        account_id: int | None = None,
        provider: str,
        label: str,
        owner_id: str = "przemek",
        default_scope: str = "HOUSEHOLD",
        default_beneficiary: str = "wspolne",
        country: str = "PL",
        language: str = "pl",
        auth_mode: str = "oauth_token",
        credentials: Mapping[str, Any] | None = None,
        enabled: bool = True,
        auto_sync_interval_minutes: int = 60,
        auto_mark_shopping: bool = False,
        status: str | None = None,
        last_error: str | None = None,
    ) -> dict[str, Any]:
        prov = str(provider or "").strip().lower()
        if prov not in ("lidl", "biedronka", "rossmann", "myorlen", "tauron"):
            raise ValueError(f"Nieobsługiwany dostawca e-paragonów/faktur: {provider!r} (dozwolone: lidl, biedronka, rossmann, myorlen, tauron)")
        from .household import get_household_config  # noqa: PLC0415

        hh = get_household_config()
        adult_ids = tuple(hh.adult_ids) or ("przemek", "marta")
        own = str(owner_id or adult_ids[0]).strip().lower()
        if own not in adult_ids:
            own = adult_ids[0]
        sc = str(default_scope or "HOUSEHOLD").strip()
        valid_scopes = {"HOUSEHOLD", *(f"PRIVATE:{aid}" for aid in adult_ids)}
        if sc not in valid_scopes:
            sc = "HOUSEHOLD"
        ben = str(default_beneficiary or ("dom" if prov in ("myorlen", "tauron") else "wspolne")).strip().lower() or "wspolne"
        amode = str(auth_mode or "oauth_token").strip().lower()
        if amode not in ("oauth_token", "session_token", "imap_email", "credentials"):
            amode = "credentials" if prov in ("rossmann", "myorlen", "tauron") else "oauth_token"
        prov_names = {
            "lidl": "Lidl Plus",
            "biedronka": "Moja Biedronka",
            "rossmann": "Rossmann PL",
            "myorlen": "eBOK myORLEN (Gaz)",
            "tauron": "Mój TAURON (Prąd)",
        }
        lbl = (label or "").strip() or f"{prov_names[prov]} ({hh.display_name(own)})"
        cc = (country or "PL").strip().upper()[:2] or "PL"
        lang = (language or "pl").strip().lower()[:2] or "pl"
        iv = max(5, min(1440, int(auto_sync_interval_minutes or 60)))

        with self._tx() as cur:
            if account_id is not None:
                cur.execute(
                    "SELECT credentials_json, status, last_error FROM receipt_provider_accounts WHERE account_id = %s",
                    (int(account_id),),
                )
                prev = cur.fetchone()
                if prev is None:
                    raise FileNotFoundError(f"Nie znaleziono konta e-paragonów #{account_id}")
                try:
                    merged_creds = json.loads(prev[0] or "{}")
                    if not isinstance(merged_creds, dict):
                        merged_creds = {}
                except Exception:
                    merged_creds = {}
                if credentials:
                    for k, v in dict(credentials).items():
                        if v is not None and str(v) != "":
                            merged_creds[k] = v
                eff_status = status if status in ("pending", "connected", "needs_reauth", "error") else str(prev[1] or "pending")
                eff_err = last_error if last_error is not None else str(prev[2] or "")
                cur.execute(
                    """
                    UPDATE receipt_provider_accounts
                    SET provider = %s, label = %s, owner_id = %s, default_scope = %s, default_beneficiary = %s,
                        country = %s, language = %s, auth_mode = %s, credentials_json = %s, enabled = %s,
                        auto_sync_interval_minutes = %s, auto_mark_shopping = %s, status = %s, last_error = %s,
                        updated_at = NOW()
                    WHERE account_id = %s
                    RETURNING account_id
                    """,
                    (
                        prov, lbl[:120], own, sc, ben[:32], cc, lang, amode,
                        json.dumps(merged_creds, ensure_ascii=False), bool(enabled), iv, bool(auto_mark_shopping),
                        eff_status, eff_err[:400], int(account_id),
                    ),
                )
                aid = int(cur.fetchone()[0])
            else:
                creds_dict = {k: v for k, v in dict(credentials or {}).items() if v is not None and str(v) != ""}
                has_auth = bool(
                    creds_dict.get("refresh_token")
                    or creds_dict.get("access_token")
                    or creds_dict.get("automatic_login_token")
                    or (isinstance(creds_dict.get("cookies"), list) and creds_dict.get("cookies"))
                    or (creds_dict.get("imap_host") and creds_dict.get("imap_user") and creds_dict.get("imap_password"))
                )
                eff_status = status if status in ("pending", "connected", "needs_reauth", "error") else ("connected" if has_auth else "pending")
                cur.execute(
                    """
                    INSERT INTO receipt_provider_accounts (
                        provider, label, owner_id, default_scope, default_beneficiary,
                        country, language, auth_mode, credentials_json, enabled,
                        auto_sync_interval_minutes, auto_mark_shopping, status, last_error
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING account_id
                    """,
                    (
                        prov, lbl[:120], own, sc, ben[:32], cc, lang, amode,
                        json.dumps(creds_dict, ensure_ascii=False), bool(enabled), iv, bool(auto_mark_shopping),
                        eff_status, (last_error or "")[:400],
                    ),
                )
                aid = int(cur.fetchone()[0])
        acc = self.get_receipt_provider_account(aid, include_secrets=False)
        assert acc is not None
        return acc

    def update_receipt_provider_account_tokens(self, account_id: int, credentials: Mapping[str, Any]) -> None:
        with self._tx() as cur:
            cur.execute("SELECT credentials_json FROM receipt_provider_accounts WHERE account_id = %s", (int(account_id),))
            row = cur.fetchone()
            if row is None:
                return
            try:
                merged = json.loads(row[0] or "{}")
                if not isinstance(merged, dict):
                    merged = {}
            except Exception:
                merged = {}
            for k, v in dict(credentials or {}).items():
                if v is not None and str(v) != "":
                    merged[k] = v
            cur.execute(
                "UPDATE receipt_provider_accounts SET credentials_json = %s, updated_at = NOW() WHERE account_id = %s",
                (json.dumps(merged, ensure_ascii=False), int(account_id)),
            )

    def update_receipt_provider_account_sync(
        self,
        account_id: int,
        *,
        status: str = "connected",
        last_error: str = "",
        added_count: int = 0,
        touch_last_sync: bool = True,
    ) -> None:
        eff_st = status if status in ("pending", "connected", "needs_reauth", "error") else "connected"
        with self._tx() as cur:
            if touch_last_sync:
                cur.execute(
                    """
                    UPDATE receipt_provider_accounts
                    SET status = %s,
                        last_error = %s,
                        last_sync_at = NOW(),
                        receipts_synced_count = receipts_synced_count + %s,
                        updated_at = NOW()
                    WHERE account_id = %s
                    """,
                    (eff_st, (last_error or "")[:400], max(0, int(added_count or 0)), int(account_id)),
                )
            else:
                cur.execute(
                    """
                    UPDATE receipt_provider_accounts
                    SET status = %s,
                        last_error = %s,
                        updated_at = NOW()
                    WHERE account_id = %s
                    """,
                    (eff_st, (last_error or "")[:400], int(account_id)),
                )

    def delete_receipt_provider_account(self, account_id: int) -> dict[str, Any]:
        with self._tx() as cur:
            cur.execute("DELETE FROM receipt_provider_accounts WHERE account_id = %s RETURNING account_id", (int(account_id),))
            deleted = cur.fetchone() is not None
        return {"ok": True, "deleted": deleted, "account_id": int(account_id)}

    def delete_calendar_account(self, account_id: int) -> dict[str, Any]:
        with self._tx() as cur:
            cur.execute("SELECT COUNT(*) FROM calendar_sources WHERE account_id = %s", (int(account_id),))
            cal_cnt = int(cur.fetchone()[0] or 0)
            cur.execute("DELETE FROM calendar_accounts WHERE account_id = %s", (int(account_id),))
            removed = int(cur.rowcount)
        return {"ok": True, "removed": removed, "removed_calendars": cal_cnt}

    def list_calendar_sources(
        self,
        *,
        enabled_only: bool = False,
        include_vaults: bool = True,
        source_type: str = "",
    ) -> list[dict[str, Any]]:
        where: list[str] = []
        params: list[Any] = []
        if enabled_only:
            where.append("s.enabled = TRUE")
        if not include_vaults:
            where.append("s.scope = 'HOUSEHOLD'")
        st_f = (source_type or "").strip().lower()
        if st_f in ("ics", "google"):
            where.append("s.source_type = %s")
            params.append(st_f)
        where_sql = ("WHERE " + " AND ".join(where)) if where else ""
        with self._tx() as cur:
            cur.execute(
                f"""
                SELECT s.calendar_id, s.name, s.source_type, s.category, s.owner_id, s.scope,
                       s.access_mode, s.is_work_busy, s.is_default_write, s.enabled, s.color,
                       s.ics_url, s.account_id, s.google_calendar_id, s.timezone,
                       s.last_sync_at, s.last_error, s.events_count, s.created_at, s.updated_at,
                       a.label, a.email, a.status, a.auth_type
                FROM calendar_sources s
                LEFT JOIN calendar_accounts a ON a.account_id = s.account_id
                {where_sql}
                ORDER BY s.is_default_write DESC, s.category ASC, s.calendar_id ASC
                """,
                tuple(params),
            )
            rows = cur.fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            out.append(
                {
                    "calendar_id": int(r[0]),
                    "name": str(r[1] or ""),
                    "source_type": str(r[2] or "ics"),
                    "category": str(r[3] or "shared"),
                    "owner_id": str(r[4] or "household"),
                    "scope": str(r[5] or "HOUSEHOLD"),
                    "access_mode": str(r[6] or "read_only"),
                    "is_work_busy": bool(r[7]),
                    "is_default_write": bool(r[8]),
                    "enabled": bool(r[9]),
                    "color": str(r[10] or "#3b82f6"),
                    "ics_url": str(r[11] or ""),
                    "account_id": int(r[12]) if r[12] is not None else None,
                    "google_calendar_id": str(r[13] or ""),
                    "timezone": str(r[14] or "Europe/Warsaw"),
                    "last_sync_at": r[15].isoformat() if r[15] else None,
                    "last_error": str(r[16] or ""),
                    "events_count": int(r[17] or 0),
                    "created_at": r[18].isoformat() if r[18] else None,
                    "updated_at": r[19].isoformat() if r[19] else None,
                    "account_label": str(r[20] or "") if r[20] is not None else "",
                    "account_email": str(r[21] or "") if r[21] is not None else "",
                    "account_status": str(r[22] or "") if r[22] is not None else "",
                    "account_auth_type": str(r[23] or "") if r[23] is not None else "",
                }
            )
        return out

    def get_calendar_source(self, calendar_id: int) -> dict[str, Any] | None:
        for c in self.list_calendar_sources(enabled_only=False, include_vaults=True):
            if c["calendar_id"] == int(calendar_id):
                return c
        return None

    def upsert_calendar_source(
        self,
        *,
        calendar_id: int | None = None,
        name: str,
        source_type: str,
        category: str = "shared",
        owner_id: str = "household",
        scope: str = "",
        access_mode: str = "read_only",
        is_work_busy: bool = False,
        is_default_write: bool = False,
        enabled: bool = True,
        color: str = "#3b82f6",
        ics_url: str = "",
        account_id: int | None = None,
        google_calendar_id: str = "",
        timezone: str = "Europe/Warsaw",
    ) -> dict[str, Any]:
        stype = (source_type or "").strip().lower()
        if stype not in ("ics", "google"):
            raise ValueError("source_type musi być 'ics' lub 'google'")
        cat = (category or "shared").strip().lower()
        if cat not in ("shared", "private", "work", "family"):
            cat = "shared"
        own = (owner_id or "household").strip().lower()
        if own not in ("household", "przemek", "marta"):
            own = "household"
        sc = (scope or "").strip()
        if sc not in ("HOUSEHOLD", "PRIVATE:przemek", "PRIVATE:marta"):
            if cat in ("shared", "family") or own == "household":
                sc = "HOUSEHOLD"
            else:
                sc = f"PRIVATE:{own}"
        amode = (access_mode or "read_only").strip().lower()
        if stype == "ics" or amode not in ("read_only", "read_write"):
            amode = "read_only"
        def_w = bool(is_default_write) and amode == "read_write" and bool(enabled)
        nm = (name or "").strip()
        if not nm:
            raise ValueError("Nazwa kalendarza nie może być pusta")
        clean_ics = (ics_url or "").strip()
        clean_gcal = (google_calendar_id or "").strip()
        if stype == "ics":
            if not (clean_ics.startswith("http://") or clean_ics.startswith("https://")):
                raise ValueError("URL kalendarza ICS musi zaczynać się od http:// lub https://")
            acc_id_val = None
            clean_gcal = ""
        else:
            if account_id is None:
                raise ValueError("Kalendarz Google wymaga wyboru podpiętego konta Google (account_id)")
            acc_id_val = int(account_id)
            if not clean_gcal:
                clean_gcal = "primary"
            clean_ics = ""
        col = (color or "#3b82f6").strip()[:24]
        tz = (timezone or "Europe/Warsaw").strip()[:64]

        with self._tx() as cur:
            if def_w:
                cur.execute(
                    "UPDATE calendar_sources SET is_default_write = FALSE WHERE scope = %s AND (%s IS NULL OR calendar_id <> %s)",
                    (sc, calendar_id, calendar_id),
                )
            if calendar_id is not None:
                cur.execute(
                    """
                    UPDATE calendar_sources
                    SET name = %s, source_type = %s, category = %s, owner_id = %s, scope = %s,
                        access_mode = %s, is_work_busy = %s, is_default_write = %s, enabled = %s,
                        color = %s, ics_url = %s, account_id = %s, google_calendar_id = %s,
                        timezone = %s, updated_at = NOW()
                    WHERE calendar_id = %s
                    RETURNING calendar_id
                    """,
                    (
                        nm[:120], stype, cat, own, sc, amode, bool(is_work_busy), def_w, bool(enabled),
                        col, clean_ics, acc_id_val, clean_gcal[:240], tz, int(calendar_id),
                    ),
                )
                row = cur.fetchone()
                if row is None:
                    raise ValueError(f"Nie znaleziono kalendarza #{calendar_id}")
                cid = int(row[0])
            else:
                # Upsert seamlessly if same (account_id, google_calendar_id) already exists for Google
                if stype == "google":
                    cur.execute(
                        "SELECT calendar_id FROM calendar_sources WHERE source_type = 'google' AND account_id = %s AND google_calendar_id = %s",
                        (acc_id_val, clean_gcal[:240]),
                    )
                    existing = cur.fetchone()
                    if existing is not None:
                        cid_ex = int(existing[0])
                        cur.execute(
                            """
                            UPDATE calendar_sources
                            SET name = %s, category = %s, owner_id = %s, scope = %s,
                                access_mode = %s, is_work_busy = %s, is_default_write = %s,
                                enabled = %s, color = %s, timezone = %s, updated_at = NOW()
                            WHERE calendar_id = %s
                            RETURNING calendar_id
                            """,
                            (
                                nm[:120], cat, own, sc, amode, bool(is_work_busy), def_w,
                                bool(enabled), col, tz, cid_ex,
                            ),
                        )
                        cid = int(cur.fetchone()[0])
                    else:
                        cur.execute(
                            """
                            INSERT INTO calendar_sources (
                                name, source_type, category, owner_id, scope, access_mode,
                                is_work_busy, is_default_write, enabled, color, ics_url,
                                account_id, google_calendar_id, timezone
                            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                            RETURNING calendar_id
                            """,
                            (
                                nm[:120], stype, cat, own, sc, amode, bool(is_work_busy), def_w,
                                bool(enabled), col, clean_ics, acc_id_val, clean_gcal[:240], tz,
                            ),
                        )
                        cid = int(cur.fetchone()[0])
                else:
                    cur.execute(
                        """
                        INSERT INTO calendar_sources (
                            name, source_type, category, owner_id, scope, access_mode,
                            is_work_busy, is_default_write, enabled, color, ics_url,
                            account_id, google_calendar_id, timezone
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        RETURNING calendar_id
                        """,
                        (
                            nm[:120], stype, cat, own, sc, amode, bool(is_work_busy), def_w,
                            bool(enabled), col, clean_ics, acc_id_val, clean_gcal[:240], tz,
                        ),
                    )
                    cid = int(cur.fetchone()[0])
        res = self.get_calendar_source(cid)
        assert res is not None
        return res

    def update_calendar_source_sync(
        self,
        calendar_id: int,
        *,
        events_count: int | None = None,
        last_error: str = "",
    ) -> None:
        try:
            with self._tx() as cur:
                if events_count is not None:
                    cur.execute(
                        """
                        UPDATE calendar_sources
                        SET last_sync_at = NOW(), last_error = %s, events_count = %s, updated_at = NOW()
                        WHERE calendar_id = %s
                        """,
                        ((last_error or "")[:400], int(events_count), int(calendar_id)),
                    )
                else:
                    cur.execute(
                        """
                        UPDATE calendar_sources
                        SET last_sync_at = NOW(), last_error = %s, updated_at = NOW()
                        WHERE calendar_id = %s
                        """,
                        ((last_error or "")[:400], int(calendar_id)),
                    )
        except Exception:
            pass

    def delete_calendar_source(self, calendar_id: int) -> dict[str, Any]:
        with self._tx() as cur:
            cur.execute("DELETE FROM calendar_sources WHERE calendar_id = %s", (int(calendar_id),))
            removed = int(cur.rowcount)
        return {"ok": True, "removed": removed}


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

    def append_utterance(
        self,
        zone: str,
        speaker: str,
        text: str,
        *,
        ts: float | None = None,
        external_utterance_id: str | None = None,
    ) -> None:
        now = time.time() if ts is None else ts
        key = f"l1:{zone}"
        uid = (external_utterance_id or "").strip() or None
        obj: dict[str, Any] = {"ts": now, "speaker": speaker, "text": text}
        if uid:
            obj["uid"] = uid
        pipe = self._r.pipeline()
        if uid:
            try:
                recent = self._r.zrevrange(key, 0, 29, withscores=True)
                for raw_member, old_score in recent:
                    try:
                        parsed = json.loads(raw_member)
                    except Exception:
                        continue
                    if isinstance(parsed, dict) and parsed.get("uid") == uid:
                        obj["ts"] = float(parsed.get("ts") or old_score or now)
                        pipe.zrem(key, raw_member)
                        now = float(old_score)
                        break
            except Exception:
                pass
        payload = json.dumps(obj, ensure_ascii=False)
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

    def rename_speaker(self, old_speaker: str, new_speaker: str) -> int:
        """Retroactively rewrite `speaker` across all live RAM L1 sorted sets (`l1:*`)."""
        old_l = (old_speaker or "").strip().lower()
        new_s = (new_speaker or "").strip().lower()
        if not old_l or not new_s or old_l == new_s:
            return 0
        updated = 0
        for key in self._r.scan_iter(match="l1:*"):
            rows = self._r.zrange(key, 0, -1, withscores=True)
            if not rows:
                continue
            pipe = self._r.pipeline()
            key_changed = False
            for raw_member, score in rows:
                try:
                    obj = json.loads(raw_member)
                except Exception:
                    continue
                if isinstance(obj, dict) and str(obj.get("speaker") or "").strip().lower() == old_l:
                    obj["speaker"] = new_s
                    new_member = json.dumps(obj, ensure_ascii=False)
                    pipe.zrem(key, raw_member)
                    pipe.zadd(key, {new_member: score})
                    updated += 1
                    key_changed = True
            if key_changed:
                pipe.expire(key, self.ttl_seconds)
                pipe.execute()
        return updated


class RedisTtsBus:
    """Redis Pub/Sub bus delivering synthesized TTS PCM frames from VoiceWorker to AudioGateway."""

    def __init__(self, host: str = "127.0.0.1", port: int = 6379, channel: str = "tts:play") -> None:
        import redis  # noqa: PLC0415

        self._r = redis.Redis(host=host, port=port, decode_responses=True)
        self.channel = channel

    def publish_audio(self, zone: str, pcm16: bytes, *, sample_rate: int = 22050) -> int:
        import base64  # noqa: PLC0415

        payload = json.dumps(
            {
                "zone": zone,
                "sample_rate": int(sample_rate),
                "pcm_b64": base64.b64encode(pcm16).decode("ascii"),
            },
            separators=(",", ":"),
        )
        return int(self._r.publish(self.channel, payload))

    def listen(self, on_play, *, stop_event) -> None:
        import base64  # noqa: PLC0415

        backoff = 0.5
        while not stop_event.is_set():
            pubsub = None
            try:
                pubsub = self._r.pubsub(ignore_subscribe_messages=True)
                pubsub.subscribe(self.channel)
                backoff = 0.5
                while not stop_event.is_set():
                    msg = pubsub.get_message(timeout=0.5)
                    if msg and msg.get("type") == "message":
                        try:
                            data = json.loads(str(msg["data"]))
                            pcm = base64.b64decode(data["pcm_b64"])
                            on_play(str(data["zone"]), pcm, int(data.get("sample_rate", 22050)))
                        except Exception:
                            continue
            except Exception as exc:
                if stop_event.is_set():
                    break
                log.warning("RedisTtsBus disconnected (%s); reconnecting in %.1fs", exc, backoff)
                stop_event.wait(backoff)
                backoff = min(10.0, backoff * 2.0)
            finally:
                if pubsub is not None:
                    try:
                        pubsub.close()
                    except Exception:
                        pass


class RedisPrivacyStore:
    """Shared cross-process private-mode zone state in Redis (syncs orchestrator -> audio-gateway)."""

    def __init__(self, host: str = "127.0.0.1", port: int = 6379, key: str = "alfred:private_zones") -> None:
        import redis  # noqa: PLC0415

        self._r = redis.Redis(host=host, port=port, decode_responses=True, socket_connect_timeout=2, socket_timeout=2)
        self.key = key

    def set_private(self, zone: str, enabled: bool) -> None:
        try:
            if enabled:
                self._r.sadd(self.key, zone)
            else:
                self._r.srem(self.key, zone)
        except Exception as exc:
            log.warning("RedisPrivacyStore.set_private(%s, %s) failed: %s", zone, enabled, exc)

    def is_private(self, zone: str) -> bool:
        try:
            return bool(self._r.sismember(self.key, zone))
        except Exception:
            # Fail-safe: if Redis is transiently unreachable, do not crash audio ingestion
            return False

    def list_private_zones(self) -> set[str]:
        try:
            return {str(z) for z in self._r.smembers(self.key)}
        except Exception:
            return set()

    def set_house_mode(self, mode: str) -> None:
        """Persist active HA operating mode (`day` | `night` | `movie` | `away` | `holiday`) in Redis."""
        m = (mode or "day").strip().lower()
        if m not in ("day", "night", "movie", "away", "holiday"):
            raise ValueError(f"Nieprawidłowy tryb domu HA: {mode!r}")
        try:
            self._r.set("alfred:ha_house_mode", m)
        except Exception as exc:
            log.warning("RedisPrivacyStore.set_house_mode(%s) failed: %s", m, exc)

    def get_house_mode(self) -> str:
        try:
            val = self._r.get("alfred:ha_house_mode")
            return str(val).strip().lower() if val else "day"
        except Exception:
            return "day"

    def set_presence_snapshot(self, zones: dict[str, list[str]]) -> None:
        """Share live HPS zone presence snapshot across orchestrator and admin-ui."""
        try:
            payload = json.dumps({"zones": zones, "ts": time.time()}, ensure_ascii=False)
            self._r.set("alfred:hps:presence_snapshot", payload, ex=600)
        except Exception as exc:
            log.debug("RedisPrivacyStore.set_presence_snapshot failed: %s", exc)

    def get_presence_snapshot(self) -> dict[str, list[str]]:
        try:
            raw = self._r.get("alfred:hps:presence_snapshot")
            if not raw:
                return {}
            data = json.loads(raw)
            z = data.get("zones") if isinstance(data, dict) else None
            if isinstance(z, dict):
                return {str(k): [str(x) for x in v] for k, v in z.items() if isinstance(v, list)}
            return {}
        except Exception:
            return {}
