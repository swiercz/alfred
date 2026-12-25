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

import json
import re
import time
from typing import Any

from .classifier import AdaptiveQueryClassifier
from .embeddings import Embedder, HashingPolishEmbedder
from .llm_client import LocalLLMClient
from .storage import PostgresStore

_VAULT_OWNERS = frozenset({"przemek", "marta"})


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
        """Hourly daytime job on Gemma-4-12B: extract fresh L3 facts + pgvector embeddings from recent L2."""
        return self.run_consolidation(
            kind="hourly",
            lookback_days=1,
            lookback_hours=lookback_hours,
            date_label=date_label,
        )

    def run_nightly(self) -> dict[str, Any]:
        """Nightly dreaming: train router classifier from daytime queue + consolidate last 24h."""
        labeled = self.train_classifier_from_queue()
        cons = self.run_consolidation(kind="nightly", lookback_days=1)
        return {"router_labeled": labeled, **cons}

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
