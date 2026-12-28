"""Nightly & weekly (90-day lookback) dreaming jobs on Gemma-4-12B (DESIGN.md v2.95).

- Nightly (`run_nightly`):
  1. Labels uncertain daytime queries from `router_training_queue` with Gemma-4-12B and updates
     `AdaptiveQueryClassifier` + `router_training_examples`.
  2. Runs `knowledge-consolidation` on the last 1 day of L2 summaries + existing L3 facts,
     persisting new unconfirmed L3 facts, KG entities, and KG relations permanently in PostgreSQL.
- Weekly (`run_weekly_deep`, default 90-day lookback):
  1. Re-consolidates the last 90 days of L2/L3 records in batches on Gemma-4-12B for deeper
     cross-week fact linking, duplicate detection, and contradiction discovery.
"""

from __future__ import annotations

import collections
import datetime as dt
import functools
import hashlib
import inspect
import json
import logging
import re
import socket
import time
import urllib.error
from typing import Any, Callable, Sequence

from .classifier import AdaptiveQueryClassifier
from .egress import sanitize_untrusted
from .embeddings import Embedder, HashingPolishEmbedder
from .llm_client import LocalLLMClient
from .priority_guard import get_priority_guard
from .privacy import L3Fact
from .storage import PostgresStore, l2_embedding_text
from .temporal import coerce_utc_datetime, resolve_l3_fact_dates

log = logging.getLogger("alfred.dreaming")


def _with_dreaming_lease(label: str):
    """Decorator acquiring a cross-container Dreaming priority lease so Sentiment yields immediately."""

    def _dec(fn):
        @functools.wraps(fn)
        def _wrapped(*args, **kwargs):
            with get_priority_guard().dreaming_lease(label):
                return fn(*args, **kwargs)

        return _wrapped

    return _dec

_VAULT_OWNERS = frozenset({"przemek", "marta"})
_TRIVIAL_MEDIA_RE = re.compile(
    r"^\s*\[?(?:obraz|zdjęcie|photo|image|sticker|naklejka|gif|wideo|video|film|załącznik|plik|audio|voice|głosówka|brak treści)\]?\s*$",
    re.IGNORECASE,
)

DREAMING_ENGINES = ("gemma", "bocian", "qwen-flash", "gemini")

_ENGINE_ALIASES: dict[str, str] = {
    "gemma": "gemma",
    "gemma-4-12b": "gemma",
    "night": "gemma",
    "bocian": "bocian",
    "bocian-s": "bocian",
    "continuous": "bocian",
    "qwen-flash": "qwen-flash",
    "qwen": "qwen-flash",
    "weekly": "qwen-flash",
    "gemini": "gemini",
    "cloud": "gemini",
}

_ENGINE_META: dict[str, tuple[str, str]] = {
    "gemma": ("Gemma-4-12B", "gemma"),
    "bocian": ("Bocian S 1.01", "bocian"),
    "qwen-flash": ("Qwen3.8-Flash", "qwen-flash"),
    "gemini": ("Gemini API", "gemini"),
}


def normalize_dreaming_engine(raw: str | None) -> str:
    key = (raw or "").strip().lower()
    return _ENGINE_ALIASES.get(key, "gemma")


def dreaming_engine_meta(engine: str | None) -> tuple[str, str]:
    eng = normalize_dreaming_engine(engine)
    return _ENGINE_META[eng]


def _parse_iso_date_opt(raw: Any) -> dt.date | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, dt.datetime):
        return raw.date()
    if isinstance(raw, dt.date):
        return raw
    s = str(raw).strip()[:10]
    if not s:
        return None
    try:
        return dt.date.fromisoformat(s)
    except ValueError as exc:
        raise ValueError(f"Nieprawidłowy format daty (wymagane RRRR-MM-DD): {raw!r}") from exc


def resolve_dreaming_date_window(
    *,
    lookback_days: int | None = None,
    date_from: dt.date | dt.datetime | str | None = None,
    date_to: dt.date | dt.datetime | str | None = None,
    all_time: bool = False,
    default_days: int = 7,
) -> dict[str, Any]:
    """Resolve manual dreaming date filters into a normalized window dict."""
    today = dt.date.today()
    d_from = _parse_iso_date_opt(date_from)
    d_to = _parse_iso_date_opt(date_to)
    if d_from and d_to and d_from > d_to:
        raise ValueError(f"Data 'Od' ({d_from.isoformat()}) nie może być późniejsza niż data 'Do' ({d_to.isoformat()}).")

    if d_from or d_to:
        eff_from_s = d_from.isoformat() if d_from else None
        eff_to_s = d_to.isoformat() if d_to else None
        if d_from and d_to:
            span_days = max(1, (d_to - d_from).days + 1)
            lbl = f"{eff_from_s} → {eff_to_s}"
            win_txt = f"od {eff_from_s} do {eff_to_s}"
        elif d_from:
            span_days = max(1, (today - d_from).days + 1)
            lbl = f"Od {eff_from_s}"
            win_txt = f"od {eff_from_s} do {today.isoformat()}"
        else:
            span_days = 0
            lbl = f"Do {eff_to_s}"
            win_txt = f"cała historia do {eff_to_s}"
        return {
            "date_from": eff_from_s,
            "date_to": eff_to_s,
            "lookback_days": span_days,
            "all_time": False,
            "strict_date_window": True,
            "label": lbl,
            "window_text": win_txt,
        }

    is_all = bool(all_time) or (lookback_days is not None and int(lookback_days) <= 0)
    if is_all:
        return {
            "date_from": None,
            "date_to": None,
            "lookback_days": 0,
            "all_time": True,
            "strict_date_window": False,
            "label": "Wszystko (cała historia)",
            "window_text": f"cała historia (do {today.isoformat()})",
        }

    days_val = max(1, min(int(lookback_days if lookback_days is not None else default_days), 3650))
    if days_val == 180:
        lbl = "Ostatnie 6 miesięcy (180 dni)"
    elif days_val == 365:
        lbl = "Ostatnie 12 miesięcy (365 dni)"
    else:
        lbl = f"Ostatnie {days_val} dni"
    return {
        "date_from": None,
        "date_to": None,
        "lookback_days": days_val,
        "all_time": False,
        "strict_date_window": True,
        "label": lbl,
        "window_text": f"ostatnie {days_val} dni (do {today.isoformat()})",
    }


def _call_with_supported_kwargs(fn: Callable[..., Any], /, **kwargs: Any) -> Any:
    """Invoke `fn(**filtered_kwargs)` forwarding only parameters accepted by `fn` (keeps unit-test mocks safe)."""
    try:
        sig = inspect.signature(fn)
        has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        if has_varkw:
            return fn(**kwargs)
        allowed = {k: v for k, v in kwargs.items() if k in sig.parameters}
        return fn(**allowed)
    except (TypeError, ValueError):
        return fn(**kwargs)


def _chunk_l2_rows_by_privacy(
    rows: Sequence[dict[str, Any]],
    *,
    isolate_private: bool,
    max_items: int,
    max_chars: int,
    max_summary_chars: int = 600,
) -> list[list[dict[str, Any]]]:
    """Chunk L2 rows while guaranteeing PRIVATE:* vaults never share a chunk with HOUSEHOLD when using cloud Gemini."""
    if not rows:
        return []
    if not isolate_private:
        return _chunk_l2_rows(rows, max_items=max_items, max_chars=max_chars, max_summary_chars=max_summary_chars)
    household_rows = [r for r in rows if not str(r.get("scope") or "HOUSEHOLD").startswith("PRIVATE:")]
    private_rows = [r for r in rows if str(r.get("scope") or "HOUSEHOLD").startswith("PRIVATE:")]
    chunks: list[list[dict[str, Any]]] = []
    if household_rows:
        chunks.extend(_chunk_l2_rows(household_rows, max_items=max_items, max_chars=max_chars, max_summary_chars=max_summary_chars))
    if private_rows:
        # Vault chunks always run locally on Gemma, so keep them Gemma-sized (<=2 items / 1200 chars)
        chunks.extend(_chunk_l2_rows(private_rows, max_items=min(max_items, 2), max_chars=min(max_chars, 1200), max_summary_chars=max_summary_chars))
    return chunks


def _norm_fact_key(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower()).rstrip(".!?")


_WORD_RE = re.compile(r"[a-zA-ZąćęłńóśźżĄĆĘŁŃÓŚŹŻ0-9]{4,}")


def _chunk_l2_rows(
    rows: Sequence[dict[str, Any]],
    *,
    max_items: int = 2,
    max_chars: int = 1200,
    max_summary_chars: int = 600,
) -> list[list[dict[str, Any]]]:
    """Split L2 threads into Gemma-safe batches bounded by both item count and total characters."""
    if not rows:
        return []
    cap_items = max(1, int(max_items))
    cap_chars = max(400, int(max_chars))
    chunks: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    cur_chars = 0
    for row in rows:
        summary = str(row.get("summary") or "")
        if len(summary) > max_summary_chars:
            row = {**row, "summary": summary[:max_summary_chars] + "…"}
        est = len(str(row.get("topic") or "")) + len(str(row.get("summary") or "")) + 64
        if cur and (len(cur) >= cap_items or (cur_chars + est) > cap_chars):
            chunks.append(cur)
            cur = []
            cur_chars = 0
        cur.append(row)
        cur_chars += est
    if cur:
        chunks.append(cur)
    return chunks


def _select_existing_l3_context(
    l3_rows: Sequence[Any],
    batch_rows: Sequence[dict[str, Any]],
    *,
    max_facts: int = 16,
    max_chars: int = 1100,
) -> str:
    """Select a bounded, high-relevance subset of existing L3 facts for a consolidation chunk."""
    if not l3_rows:
        return "brak"
    if len(l3_rows) <= max_facts:
        lines = [
            f"fact_id {f.fact_id} [{getattr(f, 'source_date', None) or '?'}]: {f.content} Zakres: {f.scope}."
            for f in l3_rows
        ]
        joined = "\n".join(lines)
        if len(joined) <= max_chars:
            return joined

    batch_tokens = {
        m.group(0).lower()
        for r in batch_rows
        for m in _WORD_RE.finditer(f"{r.get('topic') or ''} {r.get('summary') or ''}")
    }
    scored: list[tuple[int, int, Any]] = []
    for idx, f in enumerate(l3_rows):
        f_tokens = {m.group(0).lower() for m in _WORD_RE.finditer(str(getattr(f, "content", "") or ""))}
        overlap = len(batch_tokens & f_tokens) if batch_tokens else 0
        scored.append((overlap, -idx, f))
    scored.sort(key=lambda t: (t[0], t[1]), reverse=True)

    out_lines: list[str] = []
    total_chars = 0
    for _ov, _neg_idx, f in scored[:max_facts]:
        ln = f"fact_id {f.fact_id} [{getattr(f, 'source_date', None) or '?'}]: {f.content} Zakres: {f.scope}."
        if out_lines and total_chars + len(ln) + 1 > max_chars:
            break
        out_lines.append(ln)
        total_chars += len(ln) + 1
    return "\n".join(out_lines) if out_lines else "brak"


def _select_existing_kg_entities(
    ent_rows: Sequence[Mapping[str, Any]],
    batch_rows: Sequence[dict[str, Any]],
    *,
    max_entities: int = 40,
    max_chars: int = 800,
) -> str:
    """Select a compact, batch-relevant subset of KG entities so Gemma weekly prompts stay fast."""
    if not ent_rows:
        return "brak"
    core_names = {"przemek", "marta", "romek"}
    batch_tokens = {
        m.group(0).lower()
        for r in batch_rows
        for m in _WORD_RE.finditer(f"{r.get('topic') or ''} {r.get('summary') or ''}")
    }
    scored: list[tuple[int, int, int, Mapping[str, Any]]] = []
    for idx, e in enumerate(ent_rows):
        nm = str(e.get("name") or "").strip()
        if not nm:
            continue
        is_core = 1 if nm.lower() in core_names else 0
        toks = {m.group(0).lower() for m in _WORD_RE.finditer(nm)}
        overlap = len(batch_tokens & toks) if batch_tokens else 0
        scored.append((is_core, overlap, -idx, e))
    scored.sort(key=lambda t: (t[0], t[1], t[2]), reverse=True)

    parts: list[str] = []
    total = 0
    for _c, _ov, _ni, e in scored[:max_entities]:
        piece = f"{e.get('kind', 'topic')}: {e.get('name', '')}"
        if parts and total + len(piece) + 2 > max_chars:
            break
        parts.append(piece)
        total += len(piece) + 2
    return "; ".join(parts) if parts else "brak"


def _is_retriable_batch_error(exc: BaseException) -> bool:
    """True when an LLM batch failure is a timeout or truncated/malformed JSON that bisection can recover."""
    if isinstance(exc, (TimeoutError, socket.timeout, json.JSONDecodeError)):
        return True
    if isinstance(exc, urllib.error.URLError) and isinstance(getattr(exc, "reason", None), (TimeoutError, socket.timeout)):
        return True
    msg = str(exc).lower()
    return "timed out" in msg or "timeout" in msg or "json" in msg


def _parse_json_object(raw: str) -> dict[str, Any]:
    """Parse JSON object from LLM output, tolerating accidental markdown code fences."""
    s = (raw or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", s)
        s = re.sub(r"\s*```$", "", s).strip()
    try:
        parsed = json.loads(s)
    except json.JSONDecodeError:
        a = s.find("{")
        b = s.rfind("}")
        if a >= 0 and b > a:
            parsed = json.loads(s[a : b + 1])
        else:
            raise
    if not isinstance(parsed, dict):
        raise json.JSONDecodeError("Expected JSON object", s, 0)
    return parsed


def _enforce_dreaming_scope(nf: dict[str, Any]) -> tuple[str, str]:
    """Resolve `(scope, owner_id)` with Fail-Safe Private whenever `secret_cue` is present."""
    from .household import get_household_config  # noqa: PLC0415

    hh = get_household_config()
    vault_owners = set(hh.adult_ids) | set(_VAULT_OWNERS)
    primary = hh.primary_adult_id
    scope = str(nf.get("scope") or "HOUSEHOLD")
    about = str(nf.get("about") or "").strip().lower()
    if ":" in scope:
        owner = scope.split(":", 1)[1].strip().lower() or primary
    elif about in vault_owners:
        owner = about
    else:
        owner = primary

    if nf.get("secret_cue") is not None and not scope.startswith("PRIVATE:"):
        # Fail-Safe Private (DESIGN.md 3.3.B): any secret fact MUST land in a private vault
        vault_owner = owner if owner in vault_owners else primary
        scope = f"PRIVATE:{vault_owner}"
        owner = vault_owner
    return scope, owner


class DreamingJob:
    """Runs hourly (Gemma), nightly (Gemma), and weekly 90-day (Qwen3.8-Flash-Next / Gemma fallback) dreaming."""

    def __init__(
        self,
        *,
        llm: LocalLLMClient,
        pg: PostgresStore,
        classifier: AdaptiveQueryClassifier | None = None,
        embedder: Embedder | None = None,
        gemini: Any = None,
        model_engine: str = "gemma",
    ) -> None:
        self.llm = llm
        self.pg = pg
        self.classifier = classifier or AdaptiveQueryClassifier()
        self.embedder: Embedder = embedder or HashingPolishEmbedder()
        self.gemini = gemini
        self.model_engine = normalize_dreaming_engine(model_engine)

    def _index_fact_embedding(self, fact_id: int | None, content: str) -> None:
        if fact_id and hasattr(self.pg, "set_l3_embedding"):
            self.pg.set_l3_embedding(int(fact_id), self.embedder.embed_passage(content))

    def _resolve_l2_refs(
        self,
        raw_refs: Any,
        idx_to_sid: dict[int, str],
    ) -> list[str]:
        """Map LLM integer `source_l2_refs` (1-based) deterministically to real `memory_l2.session_id`s."""
        sids: list[str] = []
        if isinstance(raw_refs, list):
            for r in raw_refs:
                try:
                    sid = idx_to_sid.get(int(r))
                    if sid and sid not in sids:
                        sids.append(sid)
                except (TypeError, ValueError):
                    continue
        if not sids and len(idx_to_sid) == 1:
            sids = [next(iter(idx_to_sid.values()))]
        return sids

    def _upsert_l2_with_dates(
        self,
        *,
        session_id: str,
        zone: str,
        state: dict[str, Any],
        embedding: list[float] | None = None,
        scope: str | None = None,
        started_at: dt.datetime | None = None,
        updated_at: dt.datetime | None = None,
    ) -> None:
        kwargs: dict[str, Any] = {
            "session_id": session_id,
            "zone": zone,
            "state": state,
            "embedding": embedding,
        }
        if scope is not None:
            kwargs["scope"] = scope
        try:
            sig = inspect.signature(self.pg.upsert_l2_state)
            has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
            if started_at is not None and (has_varkw or "started_at" in sig.parameters):
                kwargs["started_at"] = started_at
            if updated_at is not None and (has_varkw or "updated_at" in sig.parameters):
                kwargs["updated_at"] = updated_at
        except (TypeError, ValueError):
            pass
        self.pg.upsert_l2_state(**kwargs)

    def _save_l3_with_dates(
        self,
        *,
        scope: str,
        owner_id: str,
        category: str,
        content: str,
        source: str,
        confirmed: bool = False,
        fact_date: dt.date | None = None,
        fact_date_source: str | None = None,
        source_occurred_at: dt.datetime | None = None,
    ) -> int:
        kwargs: dict[str, Any] = {
            "scope": scope,
            "owner_id": owner_id,
            "category": category,
            "content": content,
            "source": source,
            "confirmed": confirmed,
        }
        try:
            sig = inspect.signature(self.pg.save_l3_fact_candidate)
            has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
            if fact_date is not None and (has_varkw or "fact_date" in sig.parameters):
                kwargs["fact_date"] = fact_date
            if fact_date_source is not None and (has_varkw or "fact_date_source" in sig.parameters):
                kwargs["fact_date_source"] = fact_date_source
            if source_occurred_at is not None and (has_varkw or "source_occurred_at" in sig.parameters):
                kwargs["source_occurred_at"] = source_occurred_at
        except (TypeError, ValueError):
            pass
        return self.pg.save_l3_fact_candidate(**kwargs)

    @staticmethod
    def _latest_source_ts(ref_sids: list[str], sid_to_ts: dict[str, dt.datetime]) -> dt.datetime | None:
        cands = [sid_to_ts[s] for s in ref_sids if s in sid_to_ts]
        if not cands and sid_to_ts:
            cands = list(sid_to_ts.values())
        return max(cands) if cands else None

    def _link_l3_sources(self, fact_id: int | None, sids: list[str], *, relation_type: str) -> int:
        if fact_id and sids and hasattr(self.pg, "link_l3_to_l2_sources"):
            try:
                return int(self.pg.link_l3_to_l2_sources(int(fact_id), sids, relation_type=relation_type))
            except Exception as exc:
                log.debug("link_l3_to_l2_sources failed for fact %s: %s", fact_id, exc)
        return 0

    @_with_dreaming_lease("compress_l1_to_l2")
    def compress_l1_to_l2(
        self,
        *,
        max_batches: int = 12,
        max_utts_per_batch: int = 30,
        zone: str | None = None,
        include_chats: bool = True,
        max_chat_batches: int = 12,
        date_from: dt.date | dt.datetime | str | None = None,
        date_to: dt.date | dt.datetime | str | None = None,
        lookback_days: int | None = None,
        all_time: bool = False,
        model_engine: str | None = None,
        record_job: bool = False,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        """Compress unlinked voice/web-chat L1 (`session_id IS NULL`), Whisper-refined L2, and optionally chat archives -> L2."""
        eff_engine = normalize_dreaming_engine(model_engine or self.model_engine)
        # Raw L1 transcripts & raw chat messages are STRICT_LOCAL (DESIGN.md 1.2): never send to cloud Gemini!
        eff_local_engine = "gemma" if eff_engine == "gemini" else eff_engine
        has_explicit_range = bool(date_from or date_to or (lookback_days is not None and int(lookback_days) > 0))
        win = (
            resolve_dreaming_date_window(
                lookback_days=lookback_days,
                date_from=date_from,
                date_to=date_to,
                all_time=all_time,
                default_days=0,
            )
            if (has_explicit_range or all_time)
            else None
        )
        q_days = None if (win is None or win["all_time"] or win["date_from"] or win["date_to"]) else win["lookback_days"]
        q_from = win["date_from"] if win else None
        q_to = win["date_to"] if win else None

        stats: dict[str, Any] = {
            "engine": eff_local_engine,
            "requested_engine": eff_engine,
            "local_privacy_enforced": eff_engine == "gemini",
            "date_range": win["label"] if win else "Wszystko (oczekujące)",
            "voice_batches": 0,
            "voice_utterances_compressed": 0,
            "voice_l2_created": 0,
            "recompressed_l2": 0,
            "chat_batches": 0,
            "chat_messages_compressed": 0,
            "chat_l2_created": 0,
            "skipped_trivial": 0,
            "errors": 0,
        }

        from .job_tracker import JobCancelledError, check_current_job_cancelled  # noqa: PLC0415

        # 1. Re-compress any L2 threads whose L1 utterances were refined by 2nd-pass Whisper
        if hasattr(self.pg, "fetch_l2_needing_recompress"):
            recomp_items = _call_with_supported_kwargs(
                self.pg.fetch_l2_needing_recompress,
                limit=max_batches,
                date_from=q_from,
                date_to=q_to,
                days=q_days,
            )
            for item in recomp_items:
                check_current_job_cancelled()
                sid = item["session_id"]
                z = item["zone"]
                utts = item.get("utterances") or []
                if not utts:
                    if hasattr(self.pg, "clear_l2_recompress_flag"):
                        self.pg.clear_l2_recompress_flag(sid)
                    continue
                lines = [
                    f"[{sanitize_untrusted(str(u.get('speaker') or 'domownik'))[:40]}] "
                    f"{re.sub(r'\\s+', ' ', sanitize_untrusted(str(u.get('text') or ''))).strip()[:500]}"
                    for u in utts
                    if str(u.get("text") or "").strip()
                ]
                if not lines:
                    if hasattr(self.pg, "clear_l2_recompress_flag"):
                        self.pg.clear_l2_recompress_flag(sid)
                    continue
                participants = list(dict.fromkeys([str(u.get("speaker") or "domownik") for u in utts]))
                init_state = {
                    "zone": z,
                    "participants": participants,
                    "topic": item.get("topic") or "",
                    "decisions": [],
                    "tasks": [],
                    "open_questions": [],
                    "positions": [],
                }
                try:
                    resp = self._call_skill(
                        "l2-update",
                        {"l2_state": json.dumps(init_state, ensure_ascii=False), "transcript": "\n".join(lines)},
                        engine=eff_local_engine,
                        is_raw_local=True,
                    )
                    new_l2 = _parse_json_object(resp["choices"][0]["message"]["content"])
                    new_l2["zone"] = z
                    if not new_l2.get("participants"):
                        new_l2["participants"] = participants
                    emb = self.embedder.embed_passage(l2_embedding_text(z, new_l2)) if self.embedder is not None else None
                    re_ts = [t for t in (coerce_utc_datetime(u.get("ts")) for u in utts) if t is not None]
                    self._upsert_l2_with_dates(
                        session_id=sid,
                        zone=z,
                        state=new_l2,
                        embedding=emb,
                        started_at=min(re_ts) if re_ts else None,
                        updated_at=max(re_ts) if re_ts else None,
                    )
                    if hasattr(self.pg, "clear_l2_recompress_flag"):
                        self.pg.clear_l2_recompress_flag(sid)
                    stats["recompressed_l2"] += 1
                except JobCancelledError:
                    raise
                except Exception as exc:
                    log.warning("Recompress L2 %s failed: %s", sid, exc)
                    stats["errors"] += 1

        # 2. Compress unlinked voice/web-chat memory_l1 batches (`WHERE session_id IS NULL`)
        if hasattr(self.pg, "fetch_uncompressed_l1_batches"):
            batches = _call_with_supported_kwargs(
                self.pg.fetch_uncompressed_l1_batches,
                max_batches=max_batches,
                max_utts_per_batch=max_utts_per_batch,
                zone=zone,
                date_from=q_from,
                date_to=q_to,
                days=q_days,
            )
            for batch in batches:
                check_current_job_cancelled()
                utts = batch.get("utterances") or []
                if not utts:
                    continue
                z = str(batch.get("zone") or "salon")
                utt_ids = [int(u["utterance_id"]) for u in utts]
                clean_lines: list[str] = []
                participants: list[str] = []
                seen_p: set[str] = set()
                first_ts = utts[0].get("ts")
                day_str = first_ts.strftime("%Y-%m-%d") if hasattr(first_ts, "strftime") else time.strftime("%Y-%m-%d")
                for u in utts:
                    sp = sanitize_untrusted(str(u.get("speaker") or "domownik"))[:40]
                    txt = re.sub(r"\s+", " ", sanitize_untrusted(str(u.get("text") or ""))).strip()[:500]
                    if sp and sp not in seen_p:
                        seen_p.add(sp)
                        participants.append(sp)
                    if txt:
                        clean_lines.append(f"[{sp}] {txt}")
                session_id = f"l2:{z}:{day_str}:{utt_ids[0]}"
                if not clean_lines:
                    if hasattr(self.pg, "link_l1_to_l2_session"):
                        self.pg.link_l1_to_l2_session(session_id, utterance_ids=utt_ids)
                    stats["skipped_trivial"] += 1
                    continue

                init_state = {
                    "zone": z,
                    "participants": participants,
                    "topic": "",
                    "decisions": [],
                    "tasks": [],
                    "open_questions": [],
                    "positions": [],
                }
                try:
                    resp = self._call_skill(
                        "l2-update",
                        {"l2_state": json.dumps(init_state, ensure_ascii=False), "transcript": "\n".join(clean_lines)},
                        engine=eff_local_engine,
                        is_raw_local=True,
                    )
                    new_l2 = _parse_json_object(resp["choices"][0]["message"]["content"])
                    if not isinstance(new_l2, dict):
                        raise ValueError("l2-update returned non-object")
                except JobCancelledError:
                    raise
                except Exception as exc:
                    log.warning("Voice L1->L2 compression failed for %s: %s", session_id, exc)
                    stats["errors"] += 1
                    continue

                new_l2["zone"] = z
                if not new_l2.get("participants"):
                    new_l2["participants"] = participants
                if not str(new_l2.get("topic") or "").strip():
                    new_l2["topic"] = f"Rozmowa w strefie {z} ({day_str})"
                if not (new_l2.get("decisions") or new_l2.get("tasks") or new_l2.get("open_questions")):
                    new_l2["summary"] = " | ".join(clean_lines)[:420]

                emb = None
                emb_text = l2_embedding_text(z, new_l2)
                if emb_text and self.embedder is not None:
                    try:
                        emb = self.embedder.embed_passage(emb_text)
                    except Exception:
                        emb = None
                utt_ts_list = [t for t in (coerce_utc_datetime(u.get("ts")) for u in utts) if t is not None]
                self._upsert_l2_with_dates(
                    session_id=session_id,
                    zone=z,
                    state=new_l2,
                    embedding=emb,
                    started_at=min(utt_ts_list) if utt_ts_list else None,
                    updated_at=max(utt_ts_list) if utt_ts_list else None,
                )
                if hasattr(self.pg, "link_l1_to_l2_session"):
                    self.pg.link_l1_to_l2_session(session_id, utterance_ids=utt_ids)
                stats["voice_batches"] += 1
                stats["voice_utterances_compressed"] += len(utt_ids)
                stats["voice_l2_created"] += 1
                if progress_cb is not None:
                    try:
                        progress_cb(
                            {
                                "stage": f"Kompresja L1 → L2 ({dreaming_engine_meta(eff_local_engine)[0]})",
                                "done": stats["voice_batches"],
                                "total": max_batches,
                                "unit": "paczek",
                                "detail": f"Głos L1→L2: {stats['voice_l2_created']} wątków ({stats['voice_utterances_compressed']} wypow.)",
                            }
                        )
                    except Exception:
                        pass

        # 3. Optionally compress pending WhatsApp/Messenger/Signal chat archives into L2 too
        chat_stats: dict[str, Any] = {
            "batches_processed": 0,
            "messages_compressed": 0,
            "l2_sessions_created": 0,
            "skipped_trivial": 0,
            "errors": 0,
        }
        if include_chats:
            chat_stats = self.compress_chat_messages_to_l2(
                max_batches=max_chat_batches,
                date_from=q_from,
                date_to=q_to,
                lookback_days=q_days,
                all_time=bool(win["all_time"]) if win else False,
                model_engine=eff_local_engine,
                progress_cb=progress_cb,
            )
            stats["chat_batches"] = chat_stats["batches_processed"]
            stats["chat_messages_compressed"] = chat_stats["messages_compressed"]
            stats["chat_l2_created"] = chat_stats["l2_sessions_created"]
            stats["skipped_trivial"] += chat_stats["skipped_trivial"]
            stats["errors"] += chat_stats["errors"]
        stats["chat_l2"] = chat_stats

        if record_job and hasattr(self.pg, "record_kb_job"):
            total_done = stats["voice_l2_created"] + stats["recompressed_l2"] + stats["chat_l2_created"]
            rec_days = int(win["lookback_days"]) if win else 1
            self.pg.record_kb_job(
                kind="manual",
                lookback_days=rec_days,
                stats={"stage": "l1_to_l2", **{k: v for k, v in stats.items() if k != "chat_l2"}},
                status="done" if total_done > 0 or stats["skipped_trivial"] > 0 else "skipped_empty",
            )
        return stats

    @_with_dreaming_lease("compress_chats_to_l2")
    def compress_chat_messages_to_l2(
        self,
        *,
        max_batches: int = 12,
        max_msgs_per_batch: int = 30,
        platform: str | None = None,
        date_from: dt.date | dt.datetime | str | None = None,
        date_to: dt.date | dt.datetime | str | None = None,
        lookback_days: int | None = None,
        all_time: bool = False,
        model_engine: str | None = None,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        """Compress uncompressed WhatsApp/Messenger/Signal archive batches into searchable L2 threads (local LLM + pgvector).

        Idempotent: every processed message is marked `compressed_to_l2 = TRUE` with its `l2_session_id`.
        The resulting `memory_l2` rows (`zone = 'chat:<platform>'`) are automatically picked up by hourly/nightly
        and weekly consolidation to extract durable L3 facts (`pgvector`) and KG entities/relations.
        """
        eff_engine = normalize_dreaming_engine(model_engine or self.model_engine)
        eff_local_engine = "gemma" if eff_engine == "gemini" else eff_engine
        q_days = None if (all_time or date_from or date_to or lookback_days is None or int(lookback_days) <= 0) else int(lookback_days)
        stats: dict[str, Any] = {
            "engine": eff_local_engine,
            "batches_processed": 0,
            "messages_compressed": 0,
            "l2_sessions_created": 0,
            "skipped_trivial": 0,
            "errors": 0,
        }
        if not hasattr(self.pg, "fetch_uncompressed_chat_batches"):
            return stats

        batches = _call_with_supported_kwargs(
            self.pg.fetch_uncompressed_chat_batches,
            max_batches=max_batches,
            max_msgs_per_batch=max_msgs_per_batch,
            platform=platform,
            date_from=date_from,
            date_to=date_to,
            days=q_days,
        )
        total_batches = len(batches)
        if progress_cb is not None and total_batches > 0:
            try:
                progress_cb(
                    {
                        "stage": "Kompresja czatów → L2",
                        "done": 0,
                        "total": total_batches,
                        "unit": "paczek",
                        "detail": f"Przygotowano {total_batches} paczek czatów do kompresji L2…",
                    }
                )
            except Exception:
                pass
        person_reg = None
        lid_map: dict[str, str] = {}
        if hasattr(self.pg, "load_persons"):
            try:
                person_reg = self.pg.load_persons()
                if hasattr(self.pg, "load_whatsapp_lid_map"):
                    lid_map = self.pg.load_whatsapp_lid_map()
            except Exception:
                person_reg = None
        from .job_tracker import JobCancelledError, check_current_job_cancelled  # noqa: PLC0415

        for batch in batches:
            check_current_job_cancelled()
            msgs = batch.get("messages") or []
            if not msgs:
                continue
            plat = str(batch.get("platform") or "whatsapp")
            chat_id = str(batch.get("chat_id") or "")
            chat_name = sanitize_untrusted(str(batch.get("chat_name") or chat_id or plat))[:80]
            if person_reg is not None:
                chat_name = person_reg.replace_known_phones_in_text(chat_name)[:80]
            from .household import is_valid_scope_syntax  # noqa: PLC0415

            batch_scope = str(batch.get("scope") or "HOUSEHOLD")
            if not is_valid_scope_syntax(batch_scope):
                batch_scope = "HOUSEHOLD"
            msg_ids = [int(m["msg_id"]) for m in msgs]

            clean_lines: list[str] = []
            meaningful_chars = 0
            participants: list[str] = []
            seen_p: set[str] = set()
            days: list[str] = []

            for m in msgs:
                sender = sanitize_untrusted(str(m.get("sender_name") or "?"))[:40]
                if person_reg is not None:
                    sender = person_reg.normalize_participant(sender, lid_to_phone=lid_map)[:40]
                raw_txt = sanitize_untrusted(str(m.get("content") or ""))
                body = re.sub(r"\s+", " ", raw_txt).strip()[:500]
                if person_reg is not None:
                    body = person_reg.replace_known_phones_in_text(body)[:500]
                sent_at = m.get("sent_at")
                day_str = sent_at.strftime("%Y-%m-%d") if hasattr(sent_at, "strftime") else str(sent_at or "")[:10]
                if day_str:
                    days.append(day_str)
                if sender and sender not in seen_p:
                    seen_p.add(sender)
                    participants.append(sender)
                if not body or _TRIVIAL_MEDIA_RE.match(body):
                    continue
                meaningful_chars += len(body)
                date_tag = f"({day_str}) " if day_str else ""
                clean_lines.append(f"[{sender}] {date_tag}{body}")

            # Trivial media/emoji-only batch -> mark compressed without burning a Gemma call
            if meaningful_chars < 15 or not clean_lines:
                self.pg.mark_messages_compressed_to_l2(msg_ids, None)
                stats["batches_processed"] += 1
                stats["messages_compressed"] += len(msg_ids)
                stats["skipped_trivial"] += 1
                continue

            zone = f"chat:{plat}"
            first_day = days[0] if days else time.strftime("%Y-%m-%d")
            last_day = days[-1] if days else first_day
            date_span = first_day if first_day == last_day else f"{first_day}..{last_day}"
            init_state = {
                "zone": zone,
                "participants": participants,
                "topic": f"Czat {plat}: {chat_name} ({date_span})",
                "decisions": [],
                "tasks": [],
                "open_questions": [],
                "positions": [],
            }
            # Cap total transcript chars so wall-of-text 30-msg batches never time out on Gemma (-t 5)
            max_tx_chars = 4500
            transcript = "\n".join(clean_lines)
            if len(transcript) > max_tx_chars and len(clean_lines) > 3:
                head = clean_lines[:2]
                tail_kept: list[str] = []
                budget = max_tx_chars - sum(len(x) + 1 for x in head) - 24
                for ln in reversed(clean_lines[2:]):
                    if budget - (len(ln) + 1) < 0:
                        break
                    tail_kept.append(ln)
                    budget -= len(ln) + 1
                tail_kept.reverse()
                transcript = "\n".join(head + ["[...]"] + tail_kept)
            chat_hash = hashlib.sha1(chat_id.encode("utf-8")).hexdigest()[:8]
            session_id = f"l2:chat:{plat}:{chat_hash}:{first_day}:{msg_ids[0]}"

            try:
                resp = self._call_skill(
                    "l2-update",
                    {
                        "l2_state": json.dumps(init_state, ensure_ascii=False),
                        "transcript": transcript,
                    },
                    engine=eff_local_engine,
                    contains_private=batch_scope.startswith("PRIVATE:"),
                    is_raw_local=True,
                )
                new_l2 = _parse_json_object(resp["choices"][0]["message"]["content"])
                if not isinstance(new_l2, dict):
                    raise ValueError("l2-update did not return a JSON object")
            except JobCancelledError:
                raise
            except Exception as exc:
                log.warning("Chat->L2 compression failed for %s (%s): %s", chat_name, session_id, exc)
                stats["errors"] += 1
                continue

            new_l2["zone"] = zone
            if not str(new_l2.get("topic") or "").strip():
                new_l2["topic"] = init_state["topic"]
            elif chat_name.lower() not in str(new_l2["topic"]).lower():
                new_l2["topic"] = f"{chat_name} — {new_l2['topic']}"
            if not new_l2.get("participants"):
                new_l2["participants"] = participants
            # Ensure informational chats (without explicit decisions/tasks) remain searchable in L2 & L3
            if not (new_l2.get("decisions") or new_l2.get("tasks") or new_l2.get("open_questions")):
                new_l2["summary"] = " | ".join(clean_lines)[:420]
            if person_reg is not None:
                norm_parts: list[str] = []
                seen_np: set[str] = set()
                for p_raw in new_l2.get("participants") or []:
                    np_s = person_reg.normalize_participant(str(p_raw or ""), lid_to_phone=lid_map)
                    if np_s and np_s.lower() not in seen_np:
                        seen_np.add(np_s.lower())
                        norm_parts.append(np_s)
                new_l2["participants"] = norm_parts or participants
                new_l2["topic"] = person_reg.replace_known_phones_in_text(str(new_l2.get("topic") or ""))
                for list_k in ("decisions", "tasks", "open_questions", "positions"):
                    if isinstance(new_l2.get(list_k), list):
                        new_l2[list_k] = [
                            person_reg.replace_known_phones_in_text(str(x)) if isinstance(x, str) else x
                            for x in new_l2[list_k]
                        ]
                if isinstance(new_l2.get("summary"), str):
                    new_l2["summary"] = person_reg.replace_known_phones_in_text(new_l2["summary"])

            emb = None
            emb_text = l2_embedding_text(zone, new_l2)
            if emb_text and self.embedder is not None:
                try:
                    emb = self.embedder.embed_passage(emb_text)
                except Exception:
                    emb = None

            msg_ts_list = [t for t in (coerce_utc_datetime(m.get("sent_at")) for m in msgs) if t is not None]
            self._upsert_l2_with_dates(
                session_id=session_id,
                zone=zone,
                state=new_l2,
                embedding=emb,
                scope=batch_scope,
                started_at=min(msg_ts_list) if msg_ts_list else None,
                updated_at=max(msg_ts_list) if msg_ts_list else None,
            )
            self.pg.mark_messages_compressed_to_l2(msg_ids, session_id)
            stats["batches_processed"] += 1
            stats["messages_compressed"] += len(msg_ids)
            stats["l2_sessions_created"] += 1
            if progress_cb is not None:
                try:
                    progress_cb(
                        {
                            "stage": "Kompresja czatów → L2",
                            "done": stats["batches_processed"],
                            "total": total_batches,
                            "unit": "paczek",
                            "detail": f"Paczka {stats['batches_processed']}/{total_batches} ({chat_name}) • {stats['messages_compressed']} wiad. → {stats['l2_sessions_created']} L2",
                        }
                    )
                except Exception:
                    pass

        return stats

    def train_classifier_from_queue(self, *, max_samples: int = 50) -> int:
        """Nightly job: label queued uncertain daytime queries using Gemma-4-12B."""
        pending = self.pg.pop_pending_router_samples(limit=max_samples)
        labeled = 0
        for sample_id, text in pending:
            lbl = self.classifier.label_with_gemma(text, self.llm)
            if lbl is not None:
                self.pg.save_router_example(text, lbl.value, source="gemma")
                labeled += 1
            self.pg.mark_router_sample_processed(sample_id)
        return labeled

    def _call_skill(
        self,
        skill_name: str,
        inputs: dict[str, Any],
        *,
        engine: str | None = None,
        contains_private: bool = False,
        is_raw_local: bool = False,
        extra_body: dict[str, Any] | None = None,
        timeout: int | None = None,
    ) -> dict[str, Any]:
        """Invoke a dreaming skill on the selected engine while strictly keeping PRIVATE:* and raw L1/chat local."""
        eff_engine = normalize_dreaming_engine(engine or self.model_engine)

        # Hard privacy invariant (DESIGN.md 1.2 / 3.3.B):
        # PRIVATE:* vaults and raw L1 transcripts / raw chat messages NEVER leave the local host.
        if eff_engine == "gemini" and (contains_private or is_raw_local):
            eff_engine = "gemma"

        if eff_engine == "gemini":
            if self.gemini is None or not str(getattr(self.gemini, "api_key", "") or "").strip():
                raise RuntimeError("Wybrano Gemini API, ale klucz GEMINI_API_KEY nie jest skonfigurowany.")
            max_tok = int((extra_body or {}).get("max_tokens") or 2048)
            gem_timeout = min(max(30, int(timeout or 90)), 120)
            gem_res = self.gemini.run_skill(
                skill_name,
                inputs,
                data_classes=frozenset(),
                use_google_search=False,
                max_output_tokens=max_tok,
                timeout=gem_timeout,
            )
            content_str = json.dumps(gem_res, ensure_ascii=False) if isinstance(gem_res, (dict, list)) else str(gem_res)
            used_m = str(getattr(self.gemini, "last_used_model", "") or "gemini")
            return {
                "choices": [{"message": {"content": content_str}}],
                "_dreaming_backend": "gemini",
                "_dreaming_model": used_m,
            }

        slot_map = {
            "gemma": "night",
            "bocian": "continuous",
            "qwen-flash": "weekly",
        }
        slot_override = slot_map.get(eff_engine, "night")
        kwargs: dict[str, Any] = {}
        try:
            sig = inspect.signature(self.llm.run_skill)
            has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
            if extra_body is not None and (has_varkw or "extra_body" in sig.parameters):
                kwargs["extra_body"] = extra_body
            if timeout is not None and (has_varkw or "timeout" in sig.parameters):
                kwargs["timeout"] = timeout
            if has_varkw or "slot_override" in sig.parameters:
                kwargs["slot_override"] = slot_override
        except (TypeError, ValueError):
            pass
        resp = self.llm.run_skill(skill_name, inputs, **kwargs)
        if isinstance(resp, dict) and "_dreaming_backend" not in resp:
            resp = {**resp, "_dreaming_backend": eff_engine, "_dreaming_model": dreaming_engine_meta(eff_engine)[0]}
        return resp

    @_with_dreaming_lease("consolidation_l2_l3")
    def run_consolidation(
        self,
        *,
        kind: str,
        lookback_days: int | None = 1,
        lookback_hours: int | None = None,
        date_from: dt.date | dt.datetime | str | None = None,
        date_to: dt.date | dt.datetime | str | None = None,
        all_time: bool = False,
        strict_date_window: bool = False,
        model_engine: str | None = None,
        date_label: str | None = None,
        only_pending: bool = True,
        batch_size: int | None = None,
        max_batch_chars: int | None = None,
        max_l2: int = 100,
        adaptive_split: bool = True,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        """Run `knowledge-consolidation` in small resumable, KV-cache-friendly batches on the selected model."""
        eff_engine = normalize_dreaming_engine(model_engine or self.model_engine)
        use_custom_window = bool(date_from or date_to or all_time or strict_date_window or (lookback_days is not None and int(lookback_days) <= 0))
        if use_custom_window:
            win = resolve_dreaming_date_window(
                lookback_days=lookback_days,
                date_from=date_from,
                date_to=date_to,
                all_time=all_time,
                default_days=7,
            )
            eff_days = win["lookback_days"]
            eff_all_time = win["all_time"]
            eff_from = win["date_from"]
            eff_to = win["date_to"]
            eff_strict = win["strict_date_window"]
            range_lbl = win["label"]
        else:
            eff_days = max(1, int(lookback_days if lookback_days is not None else 1))
            eff_all_time = False
            eff_from = None
            eff_to = None
            eff_strict = False
            range_lbl = f"Ostatnie {lookback_hours} h" if lookback_hours is not None else f"Ostatnie {eff_days} dni"

        if batch_size is None:
            eff_batch_size = {"gemini": 8, "qwen-flash": 10, "bocian": 4, "gemma": 2}[eff_engine]
        else:
            eff_batch_size = max(1, int(batch_size))
        if max_batch_chars is None:
            eff_max_chars = {"gemini": 5000, "qwen-flash": 6000, "bocian": 2400, "gemma": 1200}[eff_engine]
        else:
            eff_max_chars = max(400, int(max_batch_chars))

        l2_limit = max(1, int(max_l2))
        if hasattr(self.pg, "fetch_l2_for_consolidation"):
            l2_rows = _call_with_supported_kwargs(
                self.pg.fetch_l2_for_consolidation,
                days=eff_days,
                hours=lookback_hours,
                date_from=eff_from,
                date_to=eff_to,
                all_time=eff_all_time,
                strict_date_window=eff_strict,
                limit=l2_limit,
                only_pending=only_pending,
                deep=False,
            )
        elif lookback_hours is not None:
            l2_rows = _call_with_supported_kwargs(self.pg.recent_l2_summaries, hours=lookback_hours, limit=l2_limit)
        else:
            l2_rows = _call_with_supported_kwargs(
                self.pg.recent_l2_summaries,
                days=eff_days,
                date_from=eff_from,
                date_to=eff_to,
                all_time=eff_all_time,
                limit=l2_limit,
            )
        l3_days = 0 if eff_all_time else max(eff_days, 90)
        l3_rows = list(
            _call_with_supported_kwargs(
                self.pg.recent_l3_facts,
                days=l3_days,
                all_time=eff_all_time,
                limit=400 if eff_all_time or eff_days >= 180 else 200,
            )
        )
        initial_chunks = _chunk_l2_rows_by_privacy(
            l2_rows,
            isolate_private=(eff_engine == "gemini"),
            max_items=eff_batch_size,
            max_chars=eff_max_chars,
        )
        stats: dict[str, Any] = {
            "stage": "l2_to_l3",
            "engine": eff_engine,
            "date_range": range_lbl,
            "date_from": eff_from,
            "date_to": eff_to,
            "all_time": eff_all_time,
            "only_pending": bool(only_pending),
            "l2_count": len(l2_rows),
            "l2_processed": 0,
            "batches": 0,
            "batches_total": len(initial_chunks),
            "batches_failed": 0,
            "batches_split": 0,
            "existing_l3_count": len(l3_rows),
            "new_facts": 0,
            "corroborated": 0,
            "l3_links_created": 0,
            "updates": 0,
            "entities": 0,
            "relations": 0,
            "gemini_calls": 0,
            "local_calls": 0,
            "local_vault_calls": 0,
        }
        if not l2_rows:
            self.pg.record_kb_job(kind=kind, lookback_days=eff_days, stats=stats, status="skipped_empty")
            return stats
        if progress_cb is not None:
            try:
                progress_cb(
                    {
                        "stage": f"L2 → L3 + KG ({dreaming_engine_meta(eff_engine)[0]} • {range_lbl})",
                        "done": 0,
                        "total": len(l2_rows),
                        "unit": "L2",
                        "detail": f"Konsolidacja {len(l2_rows)} wątków L2 w {len(initial_chunks)} paczkach ({range_lbl})…",
                    }
                )
            except Exception:
                pass

        today = date_label or time.strftime("%Y-%m-%d")
        existing_by_key = {_norm_fact_key(f.content): f.fact_id for f in l3_rows}
        person_reg_l3 = None
        if hasattr(self.pg, "load_persons"):
            try:
                person_reg_l3 = self.pg.load_persons()
            except Exception:
                person_reg_l3 = None
        _core_names = {"przemek", "marta", "romek"}

        queue: collections.deque[tuple[list[dict[str, Any]], bool]] = collections.deque(
            (c, False) for c in initial_chunks
        )
        attempt_idx = 0

        from .job_tracker import JobCancelledError, check_current_job_cancelled  # noqa: PLC0415

        while queue:
            check_current_job_cancelled()
            chunk, minimal_mode = queue.popleft()
            attempt_idx += 1
            idx_to_sid: dict[int, str] = {}
            sid_to_scope: dict[str, str] = {}
            sid_to_ts: dict[str, dt.datetime] = {}
            l2_lines: list[str] = []
            for idx, r in enumerate(chunk, start=1):
                sid = str(r.get("session_id") or "")
                r_scope = str(r.get("scope") or "HOUSEHOLD")
                r_ts = coerce_utc_datetime(r.get("updated_at"))
                if sid:
                    idx_to_sid[idx] = sid
                    sid_to_scope[sid] = r_scope
                    if r_ts is not None:
                        sid_to_ts[sid] = r_ts
                day = r_ts.strftime("%Y-%m-%d") if r_ts is not None else str(r.get("updated_at") or "")[:10]
                summ = str(r.get("summary") or "")
                if minimal_mode and len(summ) > 400:
                    summ = summ[:400] + "…"
                l2_lines.append(f"[L2#{idx}] ({r['zone']}, {day or 'dziś'}, {r_scope}): {r['topic']} — {summ}")
            l2_text = "\n".join(l2_lines)
            chunk_has_private = any(str(r.get("scope") or "HOUSEHOLD").startswith("PRIVATE:") for r in chunk)
            will_use_gemini = (eff_engine == "gemini") and (not chunk_has_private)
            ctx_l3_pool = (
                [f for f in l3_rows if not str(getattr(f, "scope", "HOUSEHOLD") or "").startswith("PRIVATE:")]
                if will_use_gemini
                else l3_rows
            )
            l3_text = (
                "brak"
                if minimal_mode
                else _select_existing_l3_context(
                    ctx_l3_pool,
                    chunk,
                    max_facts=40 if (will_use_gemini or eff_engine == "qwen-flash") else 16,
                    max_chars=3000 if (will_use_gemini or eff_engine == "qwen-flash") else 1100,
                )
            )
            max_out_tokens = 2000 if (will_use_gemini or eff_engine == "qwen-flash") else (800 if minimal_mode else 1200)

            try:
                resp = self._call_skill(
                    "knowledge-consolidation",
                    {"date": today, "l2_summaries": l2_text, "existing_facts": l3_text},
                    engine=eff_engine,
                    contains_private=chunk_has_private,
                    extra_body={"max_tokens": max_out_tokens, "cache_prompt": True},
                    timeout=120 if will_use_gemini else 480,
                )
                if resp.get("_dreaming_backend") == "gemini":
                    stats["gemini_calls"] += 1
                else:
                    stats["local_calls"] += 1
                    if eff_engine == "gemini" and chunk_has_private:
                        stats["local_vault_calls"] += 1
                parsed = _parse_json_object(resp["choices"][0]["message"]["content"])
            except JobCancelledError:
                stats["cancelled"] = True
                self.pg.record_kb_job(kind=kind, lookback_days=eff_days, stats=stats, status="cancelled")
                raise
            except Exception as exc:
                if adaptive_split and _is_retriable_batch_error(exc):
                    if len(chunk) > 1:
                        mid = len(chunk) // 2
                        stats["batches_split"] += 1
                        log.warning(
                            "L2->L3 batch #%d (%d L2 rows, %d chars) hit %s — bisecting into %d + %d and retrying",
                            attempt_idx,
                            len(chunk),
                            len(l2_text),
                            exc,
                            mid,
                            len(chunk) - mid,
                        )
                        queue.appendleft((chunk[mid:], False))
                        queue.appendleft((chunk[:mid], False))
                        continue
                    if not minimal_mode and l3_text != "brak":
                        stats["batches_split"] += 1
                        log.warning(
                            "L2->L3 single-row batch #%d (%d chars) hit %s — retrying in minimal context mode",
                            attempt_idx,
                            len(l2_text),
                            exc,
                        )
                        queue.appendleft((chunk, True))
                        continue

                stats["batches_failed"] += 1
                stats["error"] = str(exc)
                log.warning(
                    "L2->L3 consolidation batch #%d failed (%d L2 rows, %d chars, minimal=%s): %s",
                    attempt_idx,
                    len(chunk),
                    len(l2_text),
                    minimal_mode,
                    exc,
                )
                if stats["batches"] == 0:
                    self.pg.record_kb_job(kind=kind, lookback_days=eff_days, stats=stats, status="error")
                    raise
                self.pg.record_kb_job(kind=kind, lookback_days=eff_days, stats=stats, status="partial")
                return stats

            batch_l3_records: list[tuple[int, str, str]] = []  # (fact_id, scope, content_low)
            batch_l2_records: list[tuple[str, str, str]] = [
                (
                    str(r.get("session_id") or ""),
                    str(r.get("scope") or "HOUSEHOLD"),
                    f"{r.get('topic') or ''} {r.get('summary') or ''}".lower(),
                )
                for r in chunk
                if r.get("session_id")
            ]
            batch_scopes = {sc for _sid, sc, _txt in batch_l2_records}
            batch_priv_scopes = sorted(sc for sc in batch_scopes if sc.startswith("PRIVATE:"))
            default_kg_scope = batch_priv_scopes[0] if (batch_priv_scopes and "HOUSEHOLD" not in batch_scopes) else "HOUSEHOLD"

            for nf in parsed.get("new_facts", []):
                if not isinstance(nf, dict):
                    continue
                raw_content = str(nf.get("content", ""))
                if person_reg_l3 is not None and raw_content:
                    raw_content = person_reg_l3.replace_known_phones_in_text(raw_content)
                    nf["content"] = raw_content
                key = _norm_fact_key(raw_content)
                if not key:
                    continue
                ref_sids = self._resolve_l2_refs(nf.get("source_l2_refs"), idx_to_sid)
                if key in existing_by_key:
                    n_links = self._link_l3_sources(existing_by_key[key], ref_sids, relation_type="corroborated")
                    if n_links > 0:
                        stats["corroborated"] += 1
                        stats["l3_links_created"] += n_links
                    existing_scope = default_kg_scope
                    batch_l3_records.append((existing_by_key[key], existing_scope, raw_content.lower()))
                    continue
                scope, owner = _enforce_dreaming_scope(nf)
                ref_scopes = {sid_to_scope.get(s, "HOUSEHOLD") for s in ref_sids} if ref_sids else set()
                priv_ref_scopes = {sc for sc in ref_scopes if sc.startswith("PRIVATE:")}
                if priv_ref_scopes and not scope.startswith("PRIVATE:"):
                    scope = sorted(priv_ref_scopes)[0]
                    owner = scope.split(":", 1)[1]
                about_s = str(nf.get("about", ""))
                if person_reg_l3 is not None and about_s:
                    about_s = person_reg_l3.replace_known_phones_in_text(about_s)
                src_ts = self._latest_source_ts(ref_sids, sid_to_ts)
                f_date, f_date_src, norm_src_dt = resolve_l3_fact_dates(
                    content=nf["content"],
                    source_occurred_at=src_ts,
                    llm_fact_date=nf.get("fact_date"),
                )
                fid = self._save_l3_with_dates(
                    scope=scope,
                    owner_id=owner,
                    category=nf.get("category", "other"),
                    content=nf["content"],
                    source=f"[dreaming:{kind}] {about_s}",
                    confirmed=False,
                    fact_date=f_date,
                    fact_date_source=f_date_src,
                    source_occurred_at=norm_src_dt,
                )
                existing_by_key[key] = fid
                l3_rows.insert(0, L3Fact(fid, scope, nf["content"], owner, source_date=f_date.isoformat()))
                batch_l3_records.append((fid, scope, raw_content.lower()))
                self._index_fact_embedding(fid, nf["content"])
                stats["l3_links_created"] += self._link_l3_sources(fid, ref_sids, relation_type="extracted")
                stats["new_facts"] += 1

            for upd in parsed.get("updates", []):
                if not isinstance(upd, dict):
                    continue
                if hasattr(self.pg, "flag_l3_fact") and upd.get("fact_id") and upd.get("change"):
                    self.pg.flag_l3_fact(int(upd["fact_id"]), str(upd["change"]))
                stats["updates"] += 1

            def _match_kg_scope_and_targets(labels: list[str]) -> tuple[str, list[int], list[str]]:
                matched_scopes: set[str] = set()
                l3_ids: list[int] = []
                l2_ids: list[str] = []
                lows = [str(x).strip().lower() for x in labels if str(x).strip()]
                for fid, fscope, fl in batch_l3_records:
                    if any(lbl in fl for lbl in lows):
                        l3_ids.append(fid)
                        matched_scopes.add(fscope)
                for sid, l2sc, l2l in batch_l2_records:
                    if any(lbl in l2l for lbl in lows):
                        l2_ids.append(sid)
                        matched_scopes.add(l2sc)
                priv = sorted(s for s in matched_scopes if s.startswith("PRIVATE:"))
                if priv and "HOUSEHOLD" not in matched_scopes:
                    return priv[0], l3_ids, l2_ids
                if not matched_scopes:
                    return default_kg_scope, l3_ids, l2_ids
                return "HOUSEHOLD", l3_ids, l2_ids

            for ent in parsed.get("entities", []):
                if not isinstance(ent, dict) or not str(ent.get("name") or "").strip():
                    continue
                ename = str(ent["name"]).strip()
                if person_reg_l3 is not None:
                    ename = person_reg_l3.replace_known_phones_in_text(ename)
                e_aliases = [
                    person_reg_l3.replace_known_phones_in_text(str(a)) if person_reg_l3 is not None else str(a)
                    for a in (ent.get("aliases") or [])
                    if str(a or "").strip()
                ]
                e_scope, l3_ids, l2_ids = _match_kg_scope_and_targets([ename, *e_aliases])
                if ename.strip().lower() in _core_names:
                    e_scope = "HOUSEHOLD"
                eid = self.pg.upsert_kg_entity(
                    kind=str(ent.get("kind") or "topic"), name=ename, aliases=e_aliases, scope=e_scope
                )
                if eid and hasattr(self.pg, "link_kg_entity_targets") and (l3_ids or l2_ids):
                    self.pg.link_kg_entity_targets(int(eid), l3_ids=l3_ids, l2_session_ids=l2_ids, scope=e_scope)
                stats["entities"] += 1

            def _match_relation_scope(subj: str, obj: str) -> str:
                sl, ol = subj.strip().lower(), obj.strip().lower()
                matched_scopes: set[str] = set()
                for _fid, fscope, fl in batch_l3_records:
                    if sl and ol and sl in fl and ol in fl:
                        matched_scopes.add(fscope)
                for _sid, l2sc, l2l in batch_l2_records:
                    if sl and ol and sl in l2l and ol in l2l:
                        matched_scopes.add(l2sc)
                if not matched_scopes:
                    non_core = [x for x in (sl, ol) if x and x not in _core_names]
                    if non_core:
                        sc, _, _ = _match_kg_scope_and_targets(non_core)
                        return sc
                    return default_kg_scope
                priv = sorted(s for s in matched_scopes if s.startswith("PRIVATE:"))
                if priv and "HOUSEHOLD" not in matched_scopes:
                    return priv[0]
                return "HOUSEHOLD"

            for rel in parsed.get("relations", []):
                if not isinstance(rel, dict):
                    continue
                rsub = str(rel.get("subject") or "").strip()
                rpred = str(rel.get("predicate") or "").strip()
                robj = str(rel.get("object") or "").strip()
                if not (rsub and rpred and robj):
                    continue
                if person_reg_l3 is not None:
                    rsub = person_reg_l3.replace_known_phones_in_text(rsub)
                    robj = person_reg_l3.replace_known_phones_in_text(robj)
                r_scope = _match_relation_scope(rsub, robj)
                self.pg.upsert_kg_relation(
                    subject=rsub, predicate=rpred, obj=robj, scope=r_scope
                )
                stats["relations"] += 1

            if hasattr(self.pg, "mark_l2_consolidated") and idx_to_sid:
                self.pg.mark_l2_consolidated(list(idx_to_sid.values()), deep=False)
            stats["batches"] += 1
            stats["l2_processed"] += len(chunk)
            if progress_cb is not None:
                try:
                    progress_cb(
                        {
                            "stage": f"L2 → L3 + KG ({dreaming_engine_meta(eff_engine)[0]} • {range_lbl})",
                            "done": stats["l2_processed"],
                            "total": len(l2_rows),
                            "unit": "L2",
                            "detail": f"Przetworzono {stats['l2_processed']}/{len(l2_rows)} L2 • nowe fakty: {stats['new_facts']}, encje KG: {stats['entities']}",
                        }
                    )
                except Exception:
                    pass

        self.pg.record_kb_job(kind=kind, lookback_days=eff_days, stats=stats, status="done")
        return stats

    @_with_dreaming_lease("hourly_l3")
    def run_hourly_l3(
        self,
        *,
        lookback_hours: int = 1,
        date_label: str | None = None,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        """Hourly daytime job on Gemma-4-12B: compress unlinked L1 + chats -> L2, then extract L3 in safe resumable chunks."""
        l1_l2 = self.compress_l1_to_l2(max_batches=6, include_chats=True, max_chat_batches=6, progress_cb=progress_cb)
        cons = self.run_consolidation(
            kind="hourly",
            lookback_days=1,
            lookback_hours=lookback_hours,
            date_label=date_label,
            only_pending=True,
            batch_size=2,
            max_batch_chars=1200,
            max_l2=12,
            progress_cb=progress_cb,
        )
        return {"l1_to_l2": l1_l2, "chat_l2": l1_l2["chat_l2"], **cons}

    @_with_dreaming_lease("nightly_dreaming")
    def run_nightly(
        self,
        *,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        """Nightly dreaming: train router classifier, compress pending L1 + chats -> L2, consolidate pending L2 -> L3 in batches."""
        labeled = self.train_classifier_from_queue()
        l1_l2 = self.compress_l1_to_l2(max_batches=16, include_chats=True, max_chat_batches=16, progress_cb=progress_cb)
        cons = self.run_consolidation(
            kind="nightly",
            lookback_days=1,
            only_pending=True,
            batch_size=2,
            max_batch_chars=1200,
            max_l2=48,
            progress_cb=progress_cb,
        )
        return {"router_labeled": labeled, "l1_to_l2": l1_l2, "chat_l2": l1_l2["chat_l2"], **cons}

    @_with_dreaming_lease("weekly_deep_dreaming")
    def run_weekly_deep(
        self,
        *,
        lookback_days: int | None = 90,
        date_from: dt.date | dt.datetime | str | None = None,
        date_to: dt.date | dt.datetime | str | None = None,
        all_time: bool = False,
        model_engine: str | None = None,
        batch_size: int | None = None,
        only_pending: bool = False,
        adaptive_split: bool = True,
        max_l2: int | None = None,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        """Weekly deep dreaming over a configurable lookback/date window using the chosen model (Gemma/Bocian/Qwen-Flash/Gemini)."""
        has_fast_weekly = bool(getattr(self.llm, "weekly_url", None))
        if model_engine is not None:
            eff_engine = normalize_dreaming_engine(model_engine)
        elif has_fast_weekly:
            eff_engine = "qwen-flash"
        else:
            eff_engine = self.model_engine

        win = resolve_dreaming_date_window(
            lookback_days=lookback_days,
            date_from=date_from,
            date_to=date_to,
            all_time=all_time,
            default_days=90,
        )
        eff_days = win["lookback_days"]
        eff_all_time = win["all_time"]
        eff_from = win["date_from"]
        eff_to = win["date_to"]
        range_lbl = win["label"]

        is_high_cap = eff_engine in ("qwen-flash", "gemini") and (eff_engine == "gemini" or has_fast_weekly)
        if batch_size is not None:
            eff_batch_size = max(1, int(batch_size))
        elif eff_engine == "qwen-flash" and has_fast_weekly:
            eff_batch_size = 20
        elif eff_engine == "gemini":
            eff_batch_size = 12
        elif eff_engine == "bocian":
            eff_batch_size = 4
        else:
            eff_batch_size = 2

        eff_max_chars = 10000 if (eff_engine == "qwen-flash" and has_fast_weekly) else (
            7000 if eff_engine == "gemini" else (2400 if eff_engine == "bocian" else 1200)
        )
        eff_l2_limit = int(max_l2) if max_l2 is not None else (1200 if (eff_all_time or eff_days >= 180) else 400)

        if hasattr(self.pg, "fetch_l2_for_consolidation"):
            l2_rows = _call_with_supported_kwargs(
                self.pg.fetch_l2_for_consolidation,
                days=eff_days,
                date_from=eff_from,
                date_to=eff_to,
                all_time=eff_all_time,
                strict_date_window=win["strict_date_window"],
                limit=eff_l2_limit,
                only_pending=only_pending,
                deep=True,
            )
        else:
            l2_rows = _call_with_supported_kwargs(
                self.pg.recent_l2_summaries,
                days=eff_days,
                date_from=eff_from,
                date_to=eff_to,
                all_time=eff_all_time,
                limit=eff_l2_limit,
            )
        l3_rows = list(
            _call_with_supported_kwargs(
                self.pg.recent_l3_facts,
                days=0 if eff_all_time else max(eff_days, 90),
                all_time=eff_all_time,
                limit=600 if (eff_all_time or eff_days >= 180) else 300,
            )
        )
        stats: dict[str, Any] = {
            "stage": "weekly_deep",
            "engine": eff_engine,
            "date_range": range_lbl,
            "date_from": eff_from,
            "date_to": eff_to,
            "all_time": eff_all_time,
            "only_pending": bool(only_pending),
            "l2_count": len(l2_rows),
            "l2_processed": 0,
            "existing_l3_count": len(l3_rows),
            "batches": 0,
            "batches_failed": 0,
            "batches_split": 0,
            "new_facts": 0,
            "corroborated": 0,
            "l3_links_created": 0,
            "updates": 0,
            "entity_merges": 0,
            "relations": 0,
            "gemini_calls": 0,
            "local_calls": 0,
            "local_vault_calls": 0,
        }
        if not l2_rows and not l3_rows:
            self.pg.record_kb_job(kind="weekly", lookback_days=eff_days, stats=stats, status="skipped_empty")
            return stats

        existing_ent_rows = self.pg.list_kg_entities(limit=250) if hasattr(self.pg, "list_kg_entities") else []
        existing_by_key = {_norm_fact_key(f.content): f.fact_id for f in l3_rows}
        window = win["window_text"]
        initial_batches = (
            _chunk_l2_rows_by_privacy(
                l2_rows,
                isolate_private=(eff_engine == "gemini"),
                max_items=eff_batch_size,
                max_chars=eff_max_chars,
            )
            or [[]]
        )
        queue: collections.deque[tuple[list[dict[str, Any]], bool]] = collections.deque(
            (b, False) for b in initial_batches
        )

        from .job_tracker import JobCancelledError, check_current_job_cancelled  # noqa: PLC0415

        try:
            while queue:
                check_current_job_cancelled()
                batch, minimal_mode = queue.popleft()
                idx_to_sid: dict[int, str] = {}
                sid_to_scope: dict[str, str] = {}
                sid_to_ts: dict[str, dt.datetime] = {}
                batch_sids: list[str] = []
                b_lines: list[str] = []
                for idx, r in enumerate(batch, start=1):
                    sid = str(r.get("session_id") or "")
                    r_scope = str(r.get("scope") or "HOUSEHOLD")
                    r_ts = coerce_utc_datetime(r.get("updated_at"))
                    if sid:
                        idx_to_sid[idx] = sid
                        sid_to_scope[sid] = r_scope
                        if r_ts is not None:
                            sid_to_ts[sid] = r_ts
                        batch_sids.append(sid)
                    day_s = r_ts.strftime("%Y-%m-%d") if r_ts is not None else str(r.get("updated_at") or "")[:10]
                    summ = str(r.get("summary") or "")
                    if minimal_mode and len(summ) > 400:
                        summ = summ[:400] + "…"
                    b_lines.append(
                        f"[L2#{idx} | {day_s} | {r['zone']} | {r_scope}] {r['topic']}: {summ}"
                    )
                l2_text = "\n".join(b_lines) if b_lines else "brak nowych rozmów"
                batch_has_private = any(str(r.get("scope") or "HOUSEHOLD").startswith("PRIVATE:") for r in batch)
                will_use_gemini = (eff_engine == "gemini") and (not batch_has_private)
                ctx_l3_pool = (
                    [f for f in l3_rows if not str(getattr(f, "scope", "HOUSEHOLD") or "").startswith("PRIVATE:")]
                    if will_use_gemini
                    else l3_rows
                )
                l3_text = (
                    "brak"
                    if minimal_mode
                    else _select_existing_l3_context(
                        ctx_l3_pool,
                        batch,
                        max_facts=100 if (is_high_cap and not batch_has_private) else 18,
                        max_chars=8000 if (is_high_cap and not batch_has_private) else 1200,
                    )
                )
                existing_ent_text = (
                    "brak"
                    if minimal_mode
                    else _select_existing_kg_entities(
                        existing_ent_rows,
                        batch,
                        max_entities=120 if (is_high_cap and not batch_has_private) else 40,
                        max_chars=2800 if (is_high_cap and not batch_has_private) else 800,
                    )
                )
                try:
                    resp = self._call_skill(
                        "weekly-dreaming",
                        {
                            "window": window,
                            "l2_history": l2_text,
                            "existing_facts": l3_text,
                            "existing_entities": existing_ent_text,
                        },
                        engine=eff_engine,
                        contains_private=batch_has_private,
                        extra_body={
                            "max_tokens": 2000 if (is_high_cap and not batch_has_private) else (800 if minimal_mode else 1200),
                            "cache_prompt": True,
                        },
                        timeout=120 if will_use_gemini else (600 if (eff_engine == "qwen-flash" and has_fast_weekly) else 480),
                    )
                    if resp.get("_dreaming_backend") == "gemini":
                        stats["gemini_calls"] += 1
                    else:
                        stats["local_calls"] += 1
                        if eff_engine == "gemini" and batch_has_private:
                            stats["local_vault_calls"] += 1
                    parsed = _parse_json_object(resp["choices"][0]["message"]["content"])
                except JobCancelledError:
                    raise
                except Exception as exc:
                    if adaptive_split and _is_retriable_batch_error(exc):
                        if len(batch) > 1:
                            mid = len(batch) // 2
                            stats["batches_split"] += 1
                            log.warning(
                                "Weekly batch (%d L2 rows) hit %s — bisecting into %d + %d",
                                len(batch),
                                exc,
                                mid,
                                len(batch) - mid,
                            )
                            queue.appendleft((batch[mid:], False))
                            queue.appendleft((batch[:mid], False))
                            continue
                        if not minimal_mode and (l3_text != "brak" or existing_ent_text != "brak"):
                            stats["batches_split"] += 1
                            log.warning("Weekly 1-row batch hit %s — retrying in minimal mode", exc)
                            queue.appendleft((batch, True))
                            continue
                    stats["batches_failed"] += 1
                    raise

                stats["batches"] += 1
                stats["l2_processed"] += len(batch)

                for nf in parsed.get("new_facts", []):
                    if not isinstance(nf, dict):
                        continue
                    key = _norm_fact_key(nf.get("content", ""))
                    if not key:
                        continue
                    ref_sids = self._resolve_l2_refs(nf.get("source_l2_refs"), idx_to_sid)
                    if key in existing_by_key:
                        n_links = self._link_l3_sources(existing_by_key[key], ref_sids, relation_type="corroborated")
                        if n_links > 0:
                            stats["corroborated"] += 1
                            stats["l3_links_created"] += n_links
                        continue
                    scope, owner = _enforce_dreaming_scope(nf)
                    ref_scopes = {sid_to_scope.get(s, "HOUSEHOLD") for s in ref_sids} if ref_sids else set()
                    priv_ref_scopes = {sc for sc in ref_scopes if sc.startswith("PRIVATE:")}
                    if priv_ref_scopes and not scope.startswith("PRIVATE:"):
                        scope = sorted(priv_ref_scopes)[0]
                        owner = scope.split(":", 1)[1]
                    src_ts = self._latest_source_ts(ref_sids, sid_to_ts)
                    f_date, f_date_src, norm_src_dt = resolve_l3_fact_dates(
                        content=nf["content"],
                        source_occurred_at=src_ts,
                        llm_fact_date=nf.get("fact_date"),
                    )
                    fid = self._save_l3_with_dates(
                        scope=scope,
                        owner_id=owner,
                        category=nf.get("category", "other"),
                        content=nf["content"],
                        source=f"[dreaming:weekly] {nf.get('about', '')}",
                        confirmed=False,
                        fact_date=f_date,
                        fact_date_source=f_date_src,
                        source_occurred_at=norm_src_dt,
                    )
                    existing_by_key[key] = fid
                    l3_rows.insert(0, L3Fact(fid, scope, nf["content"], owner, source_date=f_date.isoformat()))
                    self._index_fact_embedding(fid, nf["content"])
                    stats["l3_links_created"] += self._link_l3_sources(fid, ref_sids, relation_type="extracted")
                    stats["new_facts"] += 1

                for upd in parsed.get("updates", []):
                    if not isinstance(upd, dict):
                        continue
                    if hasattr(self.pg, "flag_l3_fact") and upd.get("fact_id") and upd.get("change"):
                        self.pg.flag_l3_fact(int(upd["fact_id"]), str(upd["change"]))
                    stats["updates"] += 1
                b_scopes = {sc for sc in sid_to_scope.values()}
                b_priv = sorted(sc for sc in b_scopes if sc.startswith("PRIVATE:"))
                b_def_kg_scope = b_priv[0] if (b_priv and "HOUSEHOLD" not in b_scopes) else "HOUSEHOLD"
                for m in parsed.get("entity_merges", []):
                    if not isinstance(m, dict) or not str(m.get("canonical") or "").strip() or not str(m.get("alias") or "").strip():
                        continue
                    cname = str(m["canonical"]).strip()
                    m_scope = "HOUSEHOLD" if cname.strip().lower() in {"przemek", "marta", "romek"} else b_def_kg_scope
                    self.pg.upsert_kg_entity(kind=str(m.get("kind") or "topic"), name=cname, aliases=[str(m["alias"]).strip()], scope=m_scope)
                    stats["entity_merges"] += 1
                for rel in parsed.get("relations", []):
                    if not isinstance(rel, dict):
                        continue
                    rsub = str(rel.get("subject") or "").strip()
                    rpred = str(rel.get("predicate") or "").strip()
                    robj = str(rel.get("object") or "").strip()
                    if not (rsub and rpred and robj):
                        continue
                    self.pg.upsert_kg_relation(
                        subject=rsub, predicate=rpred, obj=robj, scope=b_def_kg_scope
                    )
                    stats["relations"] += 1

                if hasattr(self.pg, "mark_l2_consolidated") and batch_sids:
                    self.pg.mark_l2_consolidated(batch_sids, deep=True)
                if progress_cb is not None:
                    try:
                        progress_cb(
                            {
                                "stage": f"Weekly Deep ({dreaming_engine_meta(eff_engine)[0]} • {range_lbl})",
                                "done": stats["l2_processed"],
                                "total": len(l2_rows),
                                "unit": "L2",
                                "detail": f"Weekly: {stats['l2_processed']}/{len(l2_rows)} L2 • fakty: {stats['new_facts']}, scalenia KG: {stats['entity_merges']}",
                            }
                        )
                    except Exception:
                        pass
        except JobCancelledError:
            stats["cancelled"] = True
            self.pg.record_kb_job(kind="weekly", lookback_days=eff_days, stats=stats, status="cancelled")
            raise
        except Exception as exc:
            stats["error"] = str(exc)
            if stats["batches"] > 0:
                self.pg.record_kb_job(kind="weekly", lookback_days=eff_days, stats=stats, status="partial")
                return stats
            self.pg.record_kb_job(kind="weekly", lookback_days=eff_days, stats=stats, status="error")
            raise

        self.pg.record_kb_job(kind="weekly", lookback_days=eff_days, stats=stats, status="done")
        return stats
