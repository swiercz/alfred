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

import hashlib
import json
import logging
import re
import time
from typing import Any

from .classifier import AdaptiveQueryClassifier
from .egress import sanitize_untrusted
from .embeddings import Embedder, HashingPolishEmbedder
from .llm_client import LocalLLMClient
from .storage import PostgresStore, l2_embedding_text

log = logging.getLogger("alfred.dreaming")

_VAULT_OWNERS = frozenset({"przemek", "marta"})
_TRIVIAL_MEDIA_RE = re.compile(
    r"^\s*\[?(?:obraz|zdjęcie|photo|image|sticker|naklejka|gif|wideo|video|film|załącznik|plik|audio|voice|głosówka|brak treści)\]?\s*$",
    re.IGNORECASE,
)


def _norm_fact_key(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower()).rstrip(".!?")


def _enforce_dreaming_scope(nf: dict[str, Any]) -> tuple[str, str]:
    """Resolve `(scope, owner_id)` with Fail-Safe Private whenever `secret_cue` is present."""
    scope = str(nf.get("scope") or "HOUSEHOLD")
    about = str(nf.get("about") or "").strip().lower()
    if ":" in scope:
        owner = scope.split(":", 1)[1].strip().lower() or "przemek"
    elif about in _VAULT_OWNERS:
        owner = about
    else:
        owner = "przemek"

    if nf.get("secret_cue") is not None and not scope.startswith("PRIVATE:"):
        # Fail-Safe Private (DESIGN.md 3.3.B): any secret fact MUST land in a private vault
        vault_owner = owner if owner in _VAULT_OWNERS else "przemek"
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
    ) -> None:
        self.llm = llm
        self.pg = pg
        self.classifier = classifier or AdaptiveQueryClassifier()
        self.embedder: Embedder = embedder or HashingPolishEmbedder()

    def _index_fact_embedding(self, fact_id: int | None, content: str) -> None:
        if fact_id and hasattr(self.pg, "set_l3_embedding"):
            self.pg.set_l3_embedding(int(fact_id), self.embedder.embed_passage(content))

    def compress_chat_messages_to_l2(
        self,
        *,
        max_batches: int = 12,
        max_msgs_per_batch: int = 30,
        platform: str | None = None,
    ) -> dict[str, Any]:
        """Compress uncompressed WhatsApp/Messenger/Signal archive batches into searchable L2 threads (Gemma + pgvector).

        Idempotent: every processed message is marked `compressed_to_l2 = TRUE` with its `l2_session_id`.
        The resulting `memory_l2` rows (`zone = 'chat:<platform>'`) are automatically picked up by hourly/nightly
        and 90-day weekly consolidation to extract durable L3 facts (`pgvector`) and KG entities/relations.
        """
        stats: dict[str, Any] = {
            "batches_processed": 0,
            "messages_compressed": 0,
            "l2_sessions_created": 0,
            "skipped_trivial": 0,
            "errors": 0,
        }
        if not hasattr(self.pg, "fetch_uncompressed_chat_batches"):
            return stats

        batches = self.pg.fetch_uncompressed_chat_batches(
            max_batches=max_batches,
            max_msgs_per_batch=max_msgs_per_batch,
            platform=platform,
        )
        for batch in batches:
            msgs = batch.get("messages") or []
            if not msgs:
                continue
            plat = str(batch.get("platform") or "whatsapp")
            chat_id = str(batch.get("chat_id") or "")
            chat_name = sanitize_untrusted(str(batch.get("chat_name") or chat_id or plat))[:80]
            msg_ids = [int(m["msg_id"]) for m in msgs]

            clean_lines: list[str] = []
            meaningful_chars = 0
            participants: list[str] = []
            seen_p: set[str] = set()
            days: list[str] = []

            for m in msgs:
                sender = sanitize_untrusted(str(m.get("sender_name") or "?"))[:40]
                raw_txt = sanitize_untrusted(str(m.get("content") or ""))
                body = re.sub(r"\s+", " ", raw_txt).strip()[:500]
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
            transcript = "\n".join(clean_lines)
            chat_hash = hashlib.sha1(chat_id.encode("utf-8")).hexdigest()[:8]
            session_id = f"l2:chat:{plat}:{chat_hash}:{first_day}:{msg_ids[0]}"

            try:
                resp = self.llm.run_skill(
                    "l2-update",
                    {
                        "l2_state": json.dumps(init_state, ensure_ascii=False),
                        "transcript": transcript,
                    },
                )
                new_l2 = json.loads(resp["choices"][0]["message"]["content"])
                if not isinstance(new_l2, dict):
                    raise ValueError("l2-update did not return a JSON object")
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

            emb = None
            emb_text = l2_embedding_text(zone, new_l2)
            if emb_text and self.embedder is not None:
                try:
                    emb = self.embedder.embed_passage(emb_text)
                except Exception:
                    emb = None

            self.pg.upsert_l2_state(session_id=session_id, zone=zone, state=new_l2, embedding=emb)
            self.pg.mark_messages_compressed_to_l2(msg_ids, session_id)
            stats["batches_processed"] += 1
            stats["messages_compressed"] += len(msg_ids)
            stats["l2_sessions_created"] += 1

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

    def run_consolidation(
        self,
        *,
        kind: str,
        lookback_days: int = 1,
        lookback_hours: int | None = None,
        date_label: str | None = None,
    ) -> dict[str, Any]:
        """Run `knowledge-consolidation` on Gemma-4-12B for the given lookback window (hours or days)."""
        if lookback_hours is not None:
            l2_rows = self.pg.recent_l2_summaries(hours=lookback_hours)
        else:
            l2_rows = self.pg.recent_l2_summaries(days=lookback_days)
        l3_rows = self.pg.recent_l3_facts(days=max(lookback_days, 90))
        stats: dict[str, Any] = {
            "l2_count": len(l2_rows),
            "existing_l3_count": len(l3_rows),
            "new_facts": 0,
            "updates": 0,
            "entities": 0,
            "relations": 0,
        }
        if not l2_rows:
            self.pg.record_kb_job(kind=kind, lookback_days=lookback_days, stats=stats, status="skipped_empty")
            return stats

        l2_text = "\n".join(
            f"Temat {idx} ({r['zone']}, HOUSEHOLD): {r['topic']} — {r['summary']}"
            for idx, r in enumerate(l2_rows, start=1)
        )
        l3_text = (
            "\n".join(f"fact_id {f.fact_id}: {f.content} Zakres: {f.scope}." for f in l3_rows)
            if l3_rows
            else "brak"
        )
        today = date_label or time.strftime("%Y-%m-%d")
        existing_keys = {_norm_fact_key(f.content) for f in l3_rows}
        try:
            resp = self.llm.run_skill(
                "knowledge-consolidation",
                {"date": today, "l2_summaries": l2_text, "existing_facts": l3_text},
            )
            parsed = json.loads(resp["choices"][0]["message"]["content"])
        except Exception as exc:
            stats["error"] = str(exc)
            self.pg.record_kb_job(kind=kind, lookback_days=lookback_days, stats=stats, status="error")
            raise

        for nf in parsed.get("new_facts", []):
            key = _norm_fact_key(nf.get("content", ""))
            if not key or key in existing_keys:
                continue
            existing_keys.add(key)
            scope, owner = _enforce_dreaming_scope(nf)
            fid = self.pg.save_l3_fact_candidate(
                scope=scope,
                owner_id=owner,
                category=nf.get("category", "other"),
                content=nf["content"],
                source=f"[dreaming:{kind}] {nf.get('about', '')}",
                confirmed=False,
            )
            self._index_fact_embedding(fid, nf["content"])
            stats["new_facts"] += 1

        for upd in parsed.get("updates", []):
            if hasattr(self.pg, "flag_l3_fact") and upd.get("fact_id") and upd.get("change"):
                self.pg.flag_l3_fact(int(upd["fact_id"]), str(upd["change"]))
            stats["updates"] += 1

        for ent in parsed.get("entities", []):
            self.pg.upsert_kg_entity(
                kind=ent["kind"], name=ent["name"], aliases=ent.get("aliases", [])
            )
            stats["entities"] += 1

        for rel in parsed.get("relations", []):
            self.pg.upsert_kg_relation(
                subject=rel["subject"], predicate=rel["predicate"], obj=rel["object"]
            )
            stats["relations"] += 1

        self.pg.record_kb_job(kind=kind, lookback_days=lookback_days, stats=stats, status="done")
        return stats

    def run_hourly_l3(self, *, lookback_hours: int = 1, date_label: str | None = None) -> dict[str, Any]:
        """Hourly daytime job on Gemma-4-12B: compress new chat messages -> L2, then extract fresh L3 + pgvector."""
        chat_l2 = self.compress_chat_messages_to_l2(max_batches=8)
        cons = self.run_consolidation(
            kind="hourly",
            lookback_days=1,
            lookback_hours=lookback_hours,
            date_label=date_label,
        )
        return {"chat_l2": chat_l2, **cons}

    def run_nightly(self) -> dict[str, Any]:
        """Nightly dreaming: train router classifier, compress pending chat messages -> L2, consolidate last 24h."""
        labeled = self.train_classifier_from_queue()
        chat_l2 = self.compress_chat_messages_to_l2(max_batches=20)
        cons = self.run_consolidation(kind="nightly", lookback_days=1)
        return {"router_labeled": labeled, "chat_l2": chat_l2, **cons}

    def run_weekly_deep(self, *, lookback_days: int = 90, batch_size: int = 40) -> dict[str, Any]:
        """Weekly deep dreaming: 90-day lookback in batches using `weekly-dreaming` (Qwen3.8-Flash-Next / Gemma fallback)."""
        l2_rows = self.pg.recent_l2_summaries(days=lookback_days, limit=400)
        l3_rows = self.pg.recent_l3_facts(days=lookback_days, limit=300)
        stats: dict[str, Any] = {
            "l2_count": len(l2_rows),
            "existing_l3_count": len(l3_rows),
            "batches": 0,
            "new_facts": 0,
            "updates": 0,
            "entity_merges": 0,
            "relations": 0,
        }
        if not l2_rows and not l3_rows:
            self.pg.record_kb_job(kind="weekly", lookback_days=lookback_days, stats=stats, status="skipped_empty")
            return stats

        l3_text = (
            "\n".join(f"fact_id {f.fact_id}: {f.content} Zakres: {f.scope}." for f in l3_rows)
            if l3_rows
            else "brak"
        )
        existing_ent_rows = self.pg.list_kg_entities(limit=200) if hasattr(self.pg, "list_kg_entities") else []
        existing_ent_text = (
            "; ".join(f"{e['kind']}: {e['name']}" for e in existing_ent_rows)
            if existing_ent_rows
            else "brak"
        )
        existing_keys = {_norm_fact_key(f.content) for f in l3_rows}
        window = f"ostatnie {lookback_days} dni (do {time.strftime('%Y-%m-%d')})"
        batches = [l2_rows[i : i + max(1, batch_size)] for i in range(0, len(l2_rows), max(1, batch_size))] or [[]]

        try:
            for batch in batches:
                l2_text = (
                    "\n".join(f"[{r['updated_at'][:10]}, {r['zone']}] {r['topic']}: {r['summary']}" for r in batch)
                    if batch
                    else "brak nowych rozmów"
                )
                resp = self.llm.run_skill(
                    "weekly-dreaming",
                    {
                        "window": window,
                        "l2_history": l2_text,
                        "existing_facts": l3_text,
                        "existing_entities": existing_ent_text,
                    },
                )
                parsed = json.loads(resp["choices"][0]["message"]["content"])
                stats["batches"] += 1

                for nf in parsed.get("new_facts", []):
                    key = _norm_fact_key(nf.get("content", ""))
                    if not key or key in existing_keys:
                        continue
                    existing_keys.add(key)
                    scope, owner = _enforce_dreaming_scope(nf)
                    fid = self.pg.save_l3_fact_candidate(
                        scope=scope,
                        owner_id=owner,
                        category=nf.get("category", "other"),
                        content=nf["content"],
                        source=f"[dreaming:weekly] {nf.get('about', '')}",
                        confirmed=False,
                    )
                    self._index_fact_embedding(fid, nf["content"])
                    stats["new_facts"] += 1

                for upd in parsed.get("updates", []):
                    if hasattr(self.pg, "flag_l3_fact") and upd.get("fact_id") and upd.get("change"):
                        self.pg.flag_l3_fact(int(upd["fact_id"]), str(upd["change"]))
                    stats["updates"] += 1
                for m in parsed.get("entity_merges", []):
                    self.pg.upsert_kg_entity(kind=m["kind"], name=m["canonical"], aliases=[m["alias"]])
                    stats["entity_merges"] += 1
                for rel in parsed.get("relations", []):
                    self.pg.upsert_kg_relation(
                        subject=rel["subject"], predicate=rel["predicate"], obj=rel["object"]
                    )
                    stats["relations"] += 1
        except Exception as exc:
            stats["error"] = str(exc)
            self.pg.record_kb_job(kind="weekly", lookback_days=lookback_days, stats=stats, status="error")
            raise

        self.pg.record_kb_job(kind="weekly", lookback_days=lookback_days, stats=stats, status="done")
        return stats
