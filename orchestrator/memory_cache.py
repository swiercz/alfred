"""Redis-backed hot memory cache with version-based cross-process invalidation and sub-ms RAM KG/L3 indexes.

Architecture:
- Redis (`alfred:cache:ver:{kg,l3,agenda,persons}`) holds monotonic version counters incremented atomically
  on every committing PostgreSQL mutation (via `PostgresStore.set_cache_invalidator`).
- Each process (`admin-ui`, `orchestrator`) keeps pre-indexed in-RAM snapshots (`KGIndex`, `L3HotIndex`,
  `AgendaHotCache`, `PersonsHotCache`) and verifies freshness with a SINGLE Redis `MGET` (~0.3 ms) per turn
  that also fetches `alfred:cache:l2:active:<zone>` and `alfred:cache:qemb:<sha1>`.
- Graceful degradation: if Redis is unavailable, automatically falls back to pooled PostgreSQL with local TTL.
- Zero privacy bypass: cached items preserve exact `scope`, `owner_id`, `flags`, `known_to`, `hidden_from`
  and are strictly filtered per turn by `allowed_scopes` and `filter_l3_facts()`.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import logging
import math
import os
import re
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from .privacy import L3Fact
from .storage import PostgresStore, _extract_search_tokens, _polish_word_stem

log = logging.getLogger("alfred.memory_cache")

VER_KEY_PREFIX = "alfred:cache:ver:"
SNAP_KEY_KG = "alfred:cache:kg:v1"
SNAP_KEY_L3 = "alfred:cache:l3:v1"
SNAP_KEY_AGENDA = "alfred:cache:agenda:v1"
L2_ACTIVE_PREFIX = "alfred:cache:l2:active:"
QEMB_PREFIX = "alfred:cache:qemb:"

DEFAULT_SNAPSHOT_TTL_S = 600
DEFAULT_AGENDA_TTL_S = 120
DEFAULT_QEMB_TTL_S = 600
DEFAULT_L2_ACTIVE_TTL_S = 21600  # 6 hours
DEFAULT_MAX_HOT_L3 = 5000

_CORE_HOUSEHOLD_NAMES = frozenset({"przemek", "marta", "romek"})


def _fold_pl(text: str) -> str:
    raw = (text or "").strip().lower().replace("ł", "l")
    decomp = unicodedata.normalize("NFKD", raw)
    return "".join(ch for ch in decomp if not unicodedata.combining(ch))


def normalize_query_key(query: str) -> str:
    """Deterministic compact SHA-1 prefix for normalized query-embedding cache lookups."""
    norm = re.sub(r"\s+", " ", (query or "").strip().lower())
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:20]


def _encode_vec_b64(vec: Sequence[float]) -> str:
    try:
        import numpy as np  # noqa: PLC0415

        arr = np.asarray(vec, dtype=np.float16)
        return "f16:" + base64.b64encode(arr.tobytes()).decode("ascii")
    except Exception:
        return "json:" + json.dumps([round(float(x), 5) for x in vec])


def _decode_vec_b64(raw: str | bytes | None) -> list[float] | None:
    if not raw:
        return None
    s = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
    if s.startswith("f16:"):
        try:
            import numpy as np  # noqa: PLC0415

            buf = base64.b64decode(s[4:])
            arr = np.frombuffer(buf, dtype=np.float16).astype(np.float32)
            return arr.tolist()
        except Exception:
            return None
    if s.startswith("json:"):
        try:
            return [float(x) for x in json.loads(s[5:])]
        except Exception:
            return None
    return None


# ---------------------------------------------------------------------------
# T1: In-RAM Knowledge Graph Index (<0.3 ms query -> entities, relations, L3/L2 pointers)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class KGMatchResult:
    """Matched KG subgraph and direct L3/L2 navigation pointers (strictly scope-filtered)."""

    entities: list[dict[str, Any]] = field(default_factory=list)
    relations: list[dict[str, Any]] = field(default_factory=list)
    l3_ids: list[int] = field(default_factory=list)
    l2_ids: list[str] = field(default_factory=list)
    has_private: bool = False


class KGIndex:
    """Pre-indexed Knowledge Graph with Polish diacritic/stem matching for sub-millisecond T1 lookup."""

    def __init__(self, snapshot: Mapping[str, Any] | None = None) -> None:
        snap = snapshot or {}
        self.entities: list[dict[str, Any]] = list(snap.get("entities") or [])
        self.relations: list[dict[str, Any]] = list(snap.get("relations") or [])
        self.links: dict[str, dict[str, list[dict[str, Any]]]] = dict(snap.get("links") or {})

        self._ent_by_id: dict[int, dict[str, Any]] = {}
        self._ent_by_name_fold: dict[str, dict[str, Any]] = {}
        self._exact_label_to_ids: dict[str, list[int]] = {}
        self._stem_to_ids: dict[str, list[int]] = {}
        self._entity_stems: dict[int, list[str]] = {}
        self._rels_by_endpoint_fold: dict[str, list[dict[str, Any]]] = {}

        for e in self.entities:
            eid = int(e["id"])
            self._ent_by_id[eid] = e
            ename_fold = _fold_pl(str(e.get("name") or ""))
            if ename_fold:
                self._ent_by_name_fold[ename_fold] = e
            stems_for_e: list[str] = []
            for raw_lbl in (e.get("name"), *(e.get("aliases") or ())):
                lbl = _fold_pl(str(raw_lbl or ""))
                if not lbl or len(lbl) < 2:
                    continue
                self._exact_label_to_ids.setdefault(lbl, []).append(eid)
                toks = _extract_search_tokens(str(raw_lbl or ""), min_len=4)
                for t in toks:
                    st = _fold_pl(_polish_word_stem(t))
                    if st and st not in stems_for_e:
                        stems_for_e.append(st)
                        self._stem_to_ids.setdefault(st, []).append(eid)
            self._entity_stems[eid] = stems_for_e

        for rel in self.relations:
            sf = _fold_pl(str(rel.get("subject") or ""))
            of = _fold_pl(str(rel.get("object") or ""))
            if sf:
                self._rels_by_endpoint_fold.setdefault(sf, []).append(rel)
            if of and of != sf:
                self._rels_by_endpoint_fold.setdefault(of, []).append(rel)

    def match_query(
        self,
        query: str,
        *,
        allowed_scopes: Sequence[str],
        max_entities: int = 6,
        max_relations: int = 6,
    ) -> KGMatchResult:
        """Match query against KG entities/aliases in <0.3 ms and return scope-filtered relations & L3/L2 IDs."""
        scopes = set(str(s) for s in (allowed_scopes or ()) if s)
        if not scopes or not self.entities:
            return KGMatchResult()
        q_raw = (query or "").strip()
        if not q_raw:
            return KGMatchResult()

        q_fold = _fold_pl(q_raw)
        q_words = set(re.findall(r"[a-z0-9]+", q_fold))
        q_tokens = _extract_search_tokens(q_raw, min_len=4)
        q_stems = {_fold_pl(_polish_word_stem(t)) for t in q_tokens}

        # Score candidate entities by exact phrase/word match + distinctive Polish stem overlap
        scores: dict[int, float] = {}

        # 1. Exact label / alias word-boundary matches (catches short names like "UM", "ING")
        for lbl, eids in self._exact_label_to_ids.items():
            if " " in lbl:
                matched = lbl in q_fold
            else:
                matched = lbl in q_words
            if matched:
                bonus = 3.0 if len(lbl) >= 4 else 2.2
                for eid in eids:
                    scores[eid] = max(scores.get(eid, 0.0), bonus)

        # 2. Polish inflection stem matches (e.g. "wodomierzach" -> "wodomierz", "Zuzanną" -> "zuzan")
        stem_hits_by_eid: dict[int, int] = {}
        for qst in q_stems:
            for eid in self._stem_to_ids.get(qst, ()):
                stem_hits_by_eid[eid] = stem_hits_by_eid.get(eid, 0) + 1
            # Also handle prefix match when query word is slightly longer/shorter than stored stem
            if len(qst) >= 5:
                for st_key, eids in self._stem_to_ids.items():
                    if len(st_key) >= 5 and (st_key.startswith(qst) or qst.startswith(st_key)) and st_key != qst:
                        for eid in eids:
                            stem_hits_by_eid[eid] = stem_hits_by_eid.get(eid, 0) + 1

        for eid, cnt in stem_hits_by_eid.items():
            ent_stems = self._entity_stems.get(eid) or []
            # Single-stem entities match on 1 stem; multi-stem entities require >=1 distinctive stem (weighted by coverage)
            coverage = cnt / max(1, len(ent_stems))
            scores[eid] = scores.get(eid, 0.0) + 1.2 * cnt + 0.8 * coverage

        if not scores:
            return KGMatchResult()

        # Filter strictly by allowed_scopes and prioritize non-core entities slightly above generic household names
        # (so "Przemek" alone doesn't drown out specific entities like "ING" or "uchwała o wodomierzach")
        ranked_eids: list[int] = []
        for eid, sc in sorted(
            scores.items(),
            key=lambda kv: (
                kv[1] + (0.0 if _fold_pl(str(self._ent_by_id[kv[0]].get("name") or "")) in _CORE_HOUSEHOLD_NAMES else 0.5),
                kv[0],
            ),
            reverse=True,
        ):
            ent = self._ent_by_id.get(eid)
            if ent is None or str(ent.get("scope") or "HOUSEHOLD") not in scopes:
                continue
            ranked_eids.append(eid)
            if len(ranked_eids) >= max_entities:
                break

        if not ranked_eids:
            return KGMatchResult()

        matched_entities = [self._ent_by_id[eid] for eid in ranked_eids]
        matched_names_fold = {_fold_pl(str(e.get("name") or "")) for e in matched_entities}
        non_core_matched = {n for n in matched_names_fold if n not in _CORE_HOUSEHOLD_NAMES}

        # Collect 1-hop relations strictly within allowed_scopes
        rel_candidates: dict[int, tuple[float, dict[str, Any]]] = {}
        for ent in matched_entities:
            ef = _fold_pl(str(ent.get("name") or ""))
            # Avoid pulling every unrelated relation of Przemek/Marta/Romek unless no specific entity matched
            if ef in _CORE_HOUSEHOLD_NAMES and non_core_matched:
                continue
            for rel in self._rels_by_endpoint_fold.get(ef, ()):
                rscope = str(rel.get("scope") or "HOUSEHOLD")
                if rscope not in scopes:
                    continue
                rid = int(rel["id"])
                sf = _fold_pl(str(rel.get("subject") or ""))
                of = _fold_pl(str(rel.get("object") or ""))
                # Higher score if both endpoints match or predicate tokens appear in query
                rscore = 1.0
                if sf in matched_names_fold and of in matched_names_fold:
                    rscore += 2.0
                pred_stems = {_fold_pl(_polish_word_stem(t)) for t in _extract_search_tokens(str(rel.get("predicate") or ""), min_len=4)}
                if pred_stems & q_stems:
                    rscore += 1.0
                prev = rel_candidates.get(rid)
                if prev is None or rscore > prev[0]:
                    rel_candidates[rid] = (rscore, rel)

        matched_relations = [
            rel for _sc, rel in sorted(rel_candidates.values(), key=lambda x: x[0], reverse=True)[:max_relations]
        ]

        # Collect direct KG -> L3 and KG -> L2 provenance pointers (prioritizing non-core entities!)
        l3_ids: list[int] = []
        l2_ids: list[str] = []
        seen_l3: set[int] = set()
        seen_l2: set[str] = set()
        has_private = any(str(e.get("scope") or "").startswith("PRIVATE:") for e in matched_entities) or any(
            str(r.get("scope") or "").startswith("PRIVATE:") for r in matched_relations
        )

        # Prefer pointers from specific non-core entities; only use core household entity pointers if no specific entity matched
        link_source_entities = (
            [e for e in matched_entities if _fold_pl(str(e.get("name") or "")) not in _CORE_HOUSEHOLD_NAMES]
            if non_core_matched
            else matched_entities
        )
        for ent in link_source_entities:
            bucket = self.links.get(str(int(ent["id"]))) or {}
            for item in bucket.get("l3") or ():
                if str(item.get("scope") or "HOUSEHOLD") not in scopes:
                    continue
                fid = int(item["id"])
                if fid not in seen_l3:
                    seen_l3.add(fid)
                    l3_ids.append(fid)
            for item in bucket.get("l2") or ():
                if str(item.get("scope") or "HOUSEHOLD") not in scopes:
                    continue
                sid = str(item["id"])
                if sid not in seen_l2:
                    seen_l2.add(sid)
                    l2_ids.append(sid)

        return KGMatchResult(
            entities=matched_entities,
            relations=matched_relations,
            l3_ids=l3_ids,
            l2_ids=l2_ids,
            has_private=has_private,
        )


# ---------------------------------------------------------------------------
# T2: In-RAM Hot L3 Index (O(1) by KG fact_ids + <0.1 ms numpy cosine search)
# ---------------------------------------------------------------------------


class L3HotIndex:
    """In-RAM hot L3 cache holding up to 5,000 active facts + normalized float32 embedding matrix."""

    def __init__(self, snapshot: Mapping[str, Any] | None = None) -> None:
        snap = snapshot or {}
        self.total_active: int = int(snap.get("total_active") or 0)
        self.complete: bool = bool(snap.get("complete", True))
        self.facts: list[L3Fact] = []
        self.facts_by_id: dict[int, L3Fact] = {}
        self._fact_confirmed: dict[int, bool] = {}
        self._fact_fold_text: dict[int, str] = {}

        emb_rows: list[list[float]] = []
        self._emb_fact_ids: list[int] = []
        for raw in snap.get("facts") or ():
            f = L3Fact(
                fact_id=int(raw["fact_id"]),
                scope=str(raw["scope"]),
                content=str(raw["content"]),
                owner_id=str(raw["owner_id"]),
                category=str(raw.get("category") or "other"),
                flags=frozenset(raw.get("flags") or ()),
                known_to=frozenset(raw.get("known_to") or ()),
                hidden_from=frozenset(raw.get("hidden_from") or ()),
                source_date=raw.get("source_date"),
            )
            self.facts.append(f)
            self.facts_by_id[f.fact_id] = f
            self._fact_confirmed[f.fact_id] = bool(raw.get("confirmed", False))
            self._fact_fold_text[f.fact_id] = _fold_pl(f.content)

            emb = raw.get("embedding")
            if isinstance(emb, str):
                emb = _decode_vec_b64(emb)
            if isinstance(emb, (list, tuple)) and emb:
                emb_rows.append([float(x) for x in emb])
                self._emb_fact_ids.append(f.fact_id)

        self._emb_matrix: Any = None
        self._emb_rows: list[list[float]] = emb_rows
        if emb_rows:
            try:
                import numpy as np  # noqa: PLC0415

                mat = np.asarray(emb_rows, dtype=np.float32)
                norms = np.linalg.norm(mat, axis=1, keepdims=True)
                norms = np.where(norms > 0.0, norms, 1.0)
                self._emb_matrix = mat / norms
            except Exception:
                self._emb_matrix = None

    def get_by_ids(self, fact_ids: Sequence[int], *, include_unconfirmed: bool = True) -> list[L3Fact]:
        out: list[L3Fact] = []
        for fid in fact_ids or ():
            f = self.facts_by_id.get(int(fid))
            if f is None:
                continue
            if not include_unconfirmed and not self._fact_confirmed.get(f.fact_id, False):
                continue
            out.append(f)
        return out

    def search_hybrid(
        self,
        query: str,
        *,
        query_embedding: Sequence[float] | None = None,
        max_vector_distance: float | None = 0.185,
        limit: int = 6,
        include_unconfirmed: bool = True,
        boost_fact_ids: Sequence[int] = (),
    ) -> list[L3Fact]:
        """Sub-millisecond hybrid RRF search in RAM: KG pointer boost + lexical stems + numpy cosine similarity."""
        rrf_k = 60.0
        scores: dict[int, float] = {}

        # 0. Direct KG-guided pointer hits (highest priority when KG identified exact facts!)
        for rank, fid in enumerate(boost_fact_ids or (), start=1):
            f = self.facts_by_id.get(int(fid))
            if f is None or (not include_unconfirmed and not self._fact_confirmed.get(f.fact_id, False)):
                continue
            scores[f.fact_id] = scores.get(f.fact_id, 0.0) + 2.0 / (rrf_k + rank)

        # 1. Fast lexical stem match in RAM (non-stopwords, word-start boundary)
        tokens = _extract_search_tokens(query, min_len=4)
        if tokens:
            stems = [_fold_pl(_polish_word_stem(t)) for t in tokens[:4]]
            lex_hits: list[tuple[int, int]] = []
            for f in self.facts:
                if not include_unconfirmed and not self._fact_confirmed.get(f.fact_id, False):
                    continue
                ftxt = self._fact_fold_text.get(f.fact_id, "")
                hit_cnt = sum(1 for st in stems if re.search(rf"(?<![a-z0-9]){re.escape(st)}", ftxt))
                min_req = 2 if len(stems) >= 2 else (1 if (len(tokens[0]) >= 5 or len(tokens[0]) <= 3) else 2)
                if hit_cnt >= min_req:
                    lex_hits.append((hit_cnt, f.fact_id))
            lex_hits.sort(key=lambda x: x[0], reverse=True)
            for rank, (_cnt, fid) in enumerate(lex_hits[: limit * 2], start=1):
                scores[fid] = scores.get(fid, 0.0) + 1.0 / (rrf_k + rank)

        # 2. Vector cosine similarity in RAM (<0.1 ms via numpy BLAS!)
        if query_embedding and self._emb_fact_ids:
            dists: list[tuple[float, int]] = []
            if self._emb_matrix is not None and len(query_embedding) == self._emb_matrix.shape[1]:
                import numpy as np  # noqa: PLC0415

                qv = np.asarray(query_embedding, dtype=np.float32)
                qnorm = float(np.linalg.norm(qv))
                if qnorm > 0.0:
                    qv = qv / qnorm
                sims = (self._emb_matrix @ qv).tolist()
                for sim, fid in zip(sims, self._emb_fact_ids):
                    d = 1.0 - float(sim)
                    eff_max = float(max_vector_distance) if max_vector_distance is not None else 0.95
                    if d <= eff_max:
                        if include_unconfirmed or self._fact_confirmed.get(fid, False):
                            dists.append((d, fid))
            elif self._emb_rows and len(query_embedding) == len(self._emb_rows[0]):
                qnorm = math.sqrt(sum(float(x) * float(x) for x in query_embedding)) or 1.0
                qn = [float(x) / qnorm for x in query_embedding]
                for row, fid in zip(self._emb_rows, self._emb_fact_ids):
                    rnorm = math.sqrt(sum(x * x for x in row)) or 1.0
                    sim = sum((a / rnorm) * b for a, b in zip(row, qn))
                    d = 1.0 - sim
                    eff_max = float(max_vector_distance) if max_vector_distance is not None else 0.95
                    if d <= eff_max:
                        if include_unconfirmed or self._fact_confirmed.get(fid, False):
                            dists.append((d, fid))
            dists.sort(key=lambda x: x[0])
            for rank, (_d, fid) in enumerate(dists[: limit * 2], start=1):
                scores[fid] = scores.get(fid, 0.0) + 1.0 / (rrf_k + rank)

        ranked = sorted(scores.keys(), key=lambda fid: scores[fid], reverse=True)[: int(limit)]
        return [self.facts_by_id[fid] for fid in ranked if fid in self.facts_by_id]


# ---------------------------------------------------------------------------
# Unified HotMemoryCache (Redis MGET + Version Invalidation + RAM Partitions)
# ---------------------------------------------------------------------------


@dataclass
class TurnCachePeek:
    """Result of a single ~0.3 ms Redis MGET at turn start."""

    versions: dict[str, str]
    active_l2_session_id: str | None = None
    active_l2_summary: str = ""
    active_l2_scope: str = "HOUSEHOLD"
    active_l2_hit: bool = False
    cached_qemb: list[float] | None = None
    qemb_hit: bool = False
    redis_ok: bool = False
    redis_mget_ms: float = 0.0


class HotMemoryCache:
    """Cross-process Redis + in-RAM hot memory cache with atomic version invalidation."""

    def __init__(
        self,
        *,
        pg: PostgresStore | None = None,
        redis_client: Any = None,
        redis_host: str | None = None,
        redis_port: int | None = None,
        max_hot_l3: int = DEFAULT_MAX_HOT_L3,
        snapshot_ttl_s: int = DEFAULT_SNAPSHOT_TTL_S,
        agenda_ttl_s: int = DEFAULT_AGENDA_TTL_S,
        qemb_ttl_s: int = DEFAULT_QEMB_TTL_S,
    ) -> None:
        self.pg = pg
        self.max_hot_l3 = max(100, int(max_hot_l3))
        self.snapshot_ttl_s = max(30, int(snapshot_ttl_s))
        self.agenda_ttl_s = max(15, int(agenda_ttl_s))
        self.qemb_ttl_s = max(30, int(qemb_ttl_s))
        self._r = redis_client
        if self._r is None and redis_host is not None:
            try:
                import redis as redis_lib  # noqa: PLC0415

                self._r = redis_lib.Redis(
                    host=redis_host,
                    port=int(redis_port or 6379),
                    decode_responses=True,
                    socket_connect_timeout=1.0,
                    socket_timeout=1.0,
                )
            except Exception as exc:
                log.debug("HotMemoryCache Redis init skipped: %s", exc)
                self._r = None

        self._lock = threading.RLock()
        self._local_versions: dict[str, str] = {}
        self._kg_index: KGIndex | None = None
        self._kg_loaded_at: float = 0.0
        self._l3_index: L3HotIndex | None = None
        self._l3_loaded_at: float = 0.0
        self._agenda_snap: dict[str, Any] | None = None
        self._agenda_loaded_at: float = 0.0
        self._persons_roster: str | None = None
        self._persons_loaded_at: float = 0.0
        self._local_qemb: dict[str, tuple[float, list[float]]] = {}

        # Attach automatic post-commit invalidation to PostgresStore if supported
        if self.pg is not None and hasattr(self.pg, "set_cache_invalidator"):
            self.pg.set_cache_invalidator(self.invalidate)

    @classmethod
    def from_env(cls, *, pg: PostgresStore | None = None) -> "HotMemoryCache":
        host = os.environ.get("ALFRED_REDIS_HOST", "").strip() or None
        port = int(os.environ.get("ALFRED_REDIS_PORT", "6379"))
        return cls(pg=pg, redis_host=host, redis_port=port)

    # --- Atomic Invalidation ---

    def invalidate(self, layers: Sequence[str] | set[str]) -> None:
        """Atomically bump Redis version counters and drop affected local RAM partitions."""
        valid = {"kg", "l3", "l2", "agenda", "persons"}
        touched = {str(x).strip().lower() for x in (layers or ()) if str(x).strip().lower() in valid}
        if not touched:
            return
        with self._lock:
            for lay in touched:
                self._local_versions.pop(lay, None)
            if "kg" in touched:
                self._kg_index = None
                self._kg_loaded_at = 0.0
            if "l3" in touched:
                self._l3_index = None
                self._l3_loaded_at = 0.0
            if "agenda" in touched:
                self._agenda_snap = None
                self._agenda_loaded_at = 0.0
            if "persons" in touched:
                self._persons_roster = None
                self._persons_loaded_at = 0.0

        if self._r is None:
            return
        try:
            pipe = self._r.pipeline()
            for lay in touched:
                pipe.incr(f"{VER_KEY_PREFIX}{lay}")
            if "kg" in touched:
                pipe.delete(SNAP_KEY_KG)
            if "l3" in touched:
                pipe.delete(SNAP_KEY_L3)
            if "agenda" in touched:
                pipe.delete(SNAP_KEY_AGENDA)
            pipe.execute()
        except Exception as exc:
            log.debug("HotMemoryCache Redis invalidate skipped: %s", exc)

    def invalidate_agenda(self) -> None:
        self.invalidate({"agenda"})

    def invalidate_l3(self) -> None:
        self.invalidate({"l3"})

    def invalidate_all(self) -> None:
        self.invalidate({"kg", "l3", "l2", "agenda", "persons"})
        with self._lock:
            self._local_qemb.clear()
        if self._r is not None:
            try:
                keys = list(self._r.keys(f"{L2_ACTIVE_PREFIX}*"))
                if keys:
                    self._r.delete(*keys)
            except Exception:
                pass

    # --- Single MGET Turn Peek (~0.3 ms) ---

    def peek_turn(self, *, zone: str, query_key: str) -> TurnCachePeek:
        """Check all 4 version counters + active L2 summary + cached query embedding in ONE Redis MGET."""
        t0 = time.perf_counter()
        if self._r is None:
            with self._lock:
                local_q = self._local_qemb.get(query_key)
                qvec = local_q[1] if (local_q and (time.monotonic() - local_q[0]) < self.qemb_ttl_s) else None
            return TurnCachePeek(
                versions={},
                cached_qemb=qvec,
                qemb_hit=qvec is not None,
                redis_ok=False,
                redis_mget_ms=round((time.perf_counter() - t0) * 1000, 2),
            )

        keys = [
            f"{VER_KEY_PREFIX}kg",
            f"{VER_KEY_PREFIX}l3",
            f"{VER_KEY_PREFIX}agenda",
            f"{VER_KEY_PREFIX}persons",
            f"{L2_ACTIVE_PREFIX}{zone}",
            f"{QEMB_PREFIX}{query_key}",
        ]
        try:
            vals = self._r.mget(keys)
            elapsed = round((time.perf_counter() - t0) * 1000, 2)
        except Exception as exc:
            log.debug("HotMemoryCache Redis MGET failed: %s", exc)
            return TurnCachePeek(
                versions={},
                redis_ok=False,
                redis_mget_ms=round((time.perf_counter() - t0) * 1000, 2),
            )

        versions = {
            "kg": str(vals[0] or "0"),
            "l3": str(vals[1] or "0"),
            "agenda": str(vals[2] or "0"),
            "persons": str(vals[3] or "0"),
        }
        l2_raw = vals[4]
        l2_sid: str | None = None
        l2_sum = ""
        l2_scope = "HOUSEHOLD"
        l2_hit = False
        if l2_raw:
            try:
                parsed = json.loads(l2_raw)
                l2_sid = str(parsed.get("session_id") or "") or None
                l2_sum = str(parsed.get("summary") or "")
                l2_scope = str(parsed.get("scope") or "HOUSEHOLD")
                l2_hit = True
            except Exception:
                pass

        qemb_vec = _decode_vec_b64(vals[5])
        if qemb_vec is None:
            with self._lock:
                local_q = self._local_qemb.get(query_key)
                if local_q and (time.monotonic() - local_q[0]) < self.qemb_ttl_s:
                    qemb_vec = local_q[1]

        return TurnCachePeek(
            versions=versions,
            active_l2_session_id=l2_sid,
            active_l2_summary=l2_sum,
            active_l2_scope=l2_scope,
            active_l2_hit=l2_hit,
            cached_qemb=qemb_vec,
            qemb_hit=qemb_vec is not None,
            redis_ok=True,
            redis_mget_ms=elapsed,
        )

    # --- Active L2 & Query Embedding Writers ---

    def set_active_l2(self, *, zone: str, session_id: str | None, summary: str, scope: str = "HOUSEHOLD") -> None:
        """Cache active zone L2 summary in Redis so both orchestrator & admin-ui read it in the single MGET."""
        if self._r is None or not zone:
            return
        try:
            payload = json.dumps(
                {"session_id": session_id, "summary": summary, "scope": scope, "ts": time.time()},
                ensure_ascii=False,
            )
            self._r.setex(f"{L2_ACTIVE_PREFIX}{zone}", DEFAULT_L2_ACTIVE_TTL_S, payload)
        except Exception as exc:
            log.debug("HotMemoryCache set_active_l2 skipped: %s", exc)

    def clear_active_l2(self, zone: str) -> None:
        if self._r is None or not zone:
            return
        try:
            self._r.delete(f"{L2_ACTIVE_PREFIX}{zone}")
        except Exception:
            pass

    def store_query_embedding(self, query_key: str, vec: Sequence[float]) -> None:
        if not query_key or not vec:
            return
        vlist = [float(x) for x in vec]
        with self._lock:
            if len(self._local_qemb) > 256:
                # Evict oldest half
                oldest = sorted(self._local_qemb.items(), key=lambda kv: kv[1][0])[:128]
                for k, _ in oldest:
                    self._local_qemb.pop(k, None)
            self._local_qemb[query_key] = (time.monotonic(), vlist)
        if self._r is None:
            return
        try:
            self._r.setex(f"{QEMB_PREFIX}{query_key}", self.qemb_ttl_s, _encode_vec_b64(vlist))
        except Exception as exc:
            log.debug("HotMemoryCache store_query_embedding skipped: %s", exc)

    # --- Partition Loaders (RAM -> Redis -> PG) ---

    def get_kg_index(self, *, version_hint: str | None = None) -> tuple[KGIndex, bool]:
        """Return `(KGIndex, cache_hit)` with instant RAM check, shared Redis fallback, and PG rebuild on miss."""
        now = time.monotonic()
        with self._lock:
            if self._kg_index is not None:
                if version_hint is not None:
                    if self._local_versions.get("kg") == version_hint:
                        return self._kg_index, True
                elif (now - self._kg_loaded_at) < self.snapshot_ttl_s:
                    return self._kg_index, True

        # Try shared Redis snapshot first
        snap: dict[str, Any] | None = None
        from_redis = False
        if self._r is not None:
            try:
                raw = self._r.get(SNAP_KEY_KG)
                if raw:
                    parsed = json.loads(raw)
                    if version_hint is None or str(parsed.get("_ver", "")) == str(version_hint):
                        snap = parsed
                        from_redis = True
            except Exception as exc:
                log.debug("HotMemoryCache KG Redis read skipped: %s", exc)

        if snap is None:
            if self.pg is not None and hasattr(self.pg, "load_kg_cache_snapshot"):
                try:
                    snap = self.pg.load_kg_cache_snapshot()
                except Exception as exc:
                    log.debug("HotMemoryCache KG PG load failed: %s", exc)
                    snap = {"entities": [], "relations": [], "links": {}}
            else:
                snap = {"entities": [], "relations": [], "links": {}}
            if self._r is not None:
                try:
                    to_store = dict(snap, _ver=str(version_hint or "0"))
                    self._r.setex(SNAP_KEY_KG, self.snapshot_ttl_s, json.dumps(to_store, ensure_ascii=False))
                except Exception as exc:
                    log.debug("HotMemoryCache KG Redis write skipped: %s", exc)

        idx = KGIndex(snap)
        with self._lock:
            self._kg_index = idx
            self._kg_loaded_at = time.monotonic()
            if version_hint is not None:
                self._local_versions["kg"] = version_hint
        return idx, from_redis

    def get_l3_index(self, *, version_hint: str | None = None) -> tuple[L3HotIndex | None, bool]:
        """Return `(L3HotIndex, cache_hit)` or `(None, False)` if PG snapshot unavailable."""
        now = time.monotonic()
        with self._lock:
            if self._l3_index is not None:
                if version_hint is not None:
                    if self._local_versions.get("l3") == version_hint:
                        return self._l3_index, True
                elif (now - self._l3_loaded_at) < self.snapshot_ttl_s:
                    return self._l3_index, True

        snap: dict[str, Any] | None = None
        from_redis = False
        if self._r is not None:
            try:
                raw = self._r.get(SNAP_KEY_L3)
                if raw:
                    parsed = json.loads(raw)
                    if version_hint is None or str(parsed.get("_ver", "")) == str(version_hint):
                        snap = parsed
                        from_redis = True
            except Exception as exc:
                log.debug("HotMemoryCache L3 Redis read skipped: %s", exc)

        if snap is None:
            if self.pg is None or not hasattr(self.pg, "load_l3_cache_snapshot"):
                return None, False
            try:
                snap = self.pg.load_l3_cache_snapshot(max_facts=self.max_hot_l3)
            except Exception as exc:
                log.debug("HotMemoryCache L3 PG load failed: %s", exc)
                return None, False
            if self._r is not None:
                try:
                    # Compress embeddings as base64 float16 in Redis (~2 KB/fact)
                    compact_facts = []
                    for f in snap.get("facts") or ():
                        cf = dict(f)
                        emb = cf.get("embedding")
                        if isinstance(emb, (list, tuple)) and emb:
                            cf["embedding"] = _encode_vec_b64(emb)
                        compact_facts.append(cf)
                    to_store = {
                        "_ver": str(version_hint or "0"),
                        "total_active": snap.get("total_active", 0),
                        "complete": snap.get("complete", True),
                        "facts": compact_facts,
                    }
                    self._r.setex(SNAP_KEY_L3, self.snapshot_ttl_s, json.dumps(to_store, ensure_ascii=False))
                except Exception as exc:
                    log.debug("HotMemoryCache L3 Redis write skipped: %s", exc)

        idx = L3HotIndex(snap)
        with self._lock:
            self._l3_index = idx
            self._l3_loaded_at = time.monotonic()
            if version_hint is not None:
                self._local_versions["l3"] = version_hint
        return idx, from_redis

    def get_agenda_snapshot(
        self,
        *,
        calendar: Any = None,
        version_hint: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """Cache 30-day calendar events + active reminders + active `action_today` digests across all scopes."""
        now = time.monotonic()
        with self._lock:
            if self._agenda_snap is not None and (now - self._agenda_loaded_at) < self.agenda_ttl_s:
                if version_hint is None or self._local_versions.get("agenda") == version_hint:
                    return self._agenda_snap, True

        snap: dict[str, Any] | None = None
        from_redis = False
        if self._r is not None:
            try:
                raw = self._r.get(SNAP_KEY_AGENDA)
                if raw:
                    parsed = json.loads(raw)
                    if version_hint is None or str(parsed.get("_ver", "")) == str(version_hint):
                        snap = parsed
                        from_redis = True
            except Exception:
                pass

        if snap is None:
            all_scopes = ("HOUSEHOLD", "PRIVATE:przemek", "PRIVATE:marta")
            cal_items: list[dict[str, Any]] = []
            has_cal = False
            if calendar is not None:
                has_cal = calendar.has_sources() if hasattr(calendar, "has_sources") else bool(getattr(calendar, "ics_urls", None))
            if has_cal:
                try:
                    for ev in calendar.upcoming_events(days=31):
                        cal_items.append(
                            {
                                "kind": "calendar",
                                "title": str(ev.summary or ""),
                                "details": str(ev.description or ""),
                                "when": ev.start.strftime("%Y-%m-%d %H:%M") if getattr(ev, "start", None) else "",
                                "due_at": ev.start.isoformat() if getattr(ev, "start", None) else None,
                                "end_at": ev.end.isoformat() if getattr(ev, "end", None) else None,
                                "location": str(ev.location or ""),
                                "scope": str(getattr(ev, "scope", "HOUSEHOLD") or "HOUSEHOLD"),
                                "calendar_name": str(getattr(ev, "calendar_name", "") or ""),
                                "category": str(getattr(ev, "category", "shared") or "shared"),
                                "source_type": str(getattr(ev, "source_type", "ics") or "ics"),
                                "all_day": bool(getattr(ev, "all_day", False)),
                                "concerns": list(getattr(ev, "concerns", ()) or ()),
                                "concerns_label": str(getattr(ev, "concerns_label", "") or ""),
                                "concerns_method": str(getattr(ev, "concerns_method", "") or ""),
                                "flags": [],
                            }
                        )
                except Exception as exc:
                    log.debug("HotMemoryCache calendar fetch skipped: %s", exc)
            rems: list[dict[str, Any]] = []
            digs: list[dict[str, Any]] = []
            if self.pg is not None:
                if hasattr(self.pg, "fetch_upcoming_reminders"):
                    try:
                        rems = self.pg.fetch_upcoming_reminders(horizon_hours=31 * 24, allowed_scopes=all_scopes, limit=60)
                    except Exception:
                        pass
                if hasattr(self.pg, "recent_message_digests"):
                    try:
                        digs = self.pg.recent_message_digests(
                            action_today_only=True, days=7, limit=15, allowed_scopes=all_scopes
                        )
                    except Exception:
                        pass
            snap = {"calendar": cal_items, "reminders": rems, "digests": digs}
            if self._r is not None:
                try:
                    to_store = dict(snap, _ver=str(version_hint or "0"))
                    self._r.setex(SNAP_KEY_AGENDA, self.agenda_ttl_s, json.dumps(to_store, ensure_ascii=False))
                except Exception:
                    pass

        with self._lock:
            self._agenda_snap = snap
            self._agenda_loaded_at = time.monotonic()
            if version_hint is not None:
                self._local_versions["agenda"] = version_hint
        return snap, from_redis

    def filter_agenda_from_snapshot(
        self,
        snap: Mapping[str, Any],
        *,
        allowed_scopes: Sequence[str],
        horizon_days: int = 2,
        now: dt.datetime | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Filter cached 31-day agenda snapshot down to `(agenda_items, action_today_digests)` for `allowed_scopes`."""
        from .connectors import describe_event_timing  # noqa: PLC0415

        scopes = set(str(s) for s in (allowed_scopes or ()) if s)
        if not scopes:
            return [], []
        ref = now or dt.datetime.now().astimezone()
        ref_naive = ref.astimezone().replace(tzinfo=None) if ref.tzinfo is not None else ref
        cutoff_naive = dt.datetime.combine(
            ref_naive.date() + dt.timedelta(days=max(1, int(horizon_days))),
            dt.time(23, 59, 59),
        )
        win_start_naive = ref_naive - dt.timedelta(hours=1)

        agenda_items: list[dict[str, Any]] = []
        for item in (*(snap.get("calendar") or ()), *(snap.get("reminders") or ())):
            if str(item.get("scope") or "HOUSEHOLD") not in scopes:
                continue
            due_s = item.get("due_at") or item.get("when")
            row = dict(item)
            if due_s:
                try:
                    parsed = dt.datetime.fromisoformat(str(due_s).replace(" ", "T"))
                    if parsed.tzinfo is not None:
                        parsed = parsed.astimezone().replace(tzinfo=None)
                    end_parsed = None
                    if item.get("end_at"):
                        try:
                            ep = dt.datetime.fromisoformat(str(item["end_at"]).replace(" ", "T"))
                            end_parsed = ep.astimezone().replace(tzinfo=None) if ep.tzinfo is not None else ep
                        except ValueError:
                            end_parsed = None
                    if parsed > cutoff_naive:
                        continue
                    is_ad = bool(item.get("all_day", False))
                    if is_ad:
                        inc_end = (end_parsed.date() - dt.timedelta(days=1)) if (end_parsed and end_parsed.date() > parsed.date()) else parsed.date()
                        if inc_end < ref_naive.date():
                            continue
                    elif end_parsed is not None and end_parsed > parsed:
                        if end_parsed <= win_start_naive:
                            continue
                    elif parsed < win_start_naive:
                        continue
                    timing = describe_event_timing(parsed, end_parsed, all_day=is_ad, now=ref_naive)
                    row["when_human"] = timing["when_human"]
                    row["relative_label"] = timing["relative_label"]
                    row["day_bucket"] = timing["day_bucket"]
                except ValueError:
                    pass
            agenda_items.append(row)
        agenda_items.sort(key=lambda it: str(it.get("due_at") or it.get("when") or "9999"))

        digests = [
            dict(d)
            for d in (snap.get("digests") or ())
            if str(d.get("scope") or "HOUSEHOLD") in scopes
        ][:5]
        cap = 15 if int(horizon_days or 2) >= 7 else 10
        return agenda_items[:cap], digests
