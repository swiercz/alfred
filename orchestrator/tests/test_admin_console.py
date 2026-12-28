"""Tests for Alfred Web Admin Console, Vault Isolation, Date-Range Purge, Config Masking, and Full-Flow Web Chat."""

from __future__ import annotations

import base64
import datetime as dt
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any
from unittest.mock import patch

from audio.speaker_id import SpeakerIdentifier
from audio.stt import MockSTTBackend
from audio.tts import MockTTSBackend
from orchestrator.admin_server import (
    AlfredAdminContext,
    BridgePairingController,
    DockerUnixClient,
    EnvConfigManager,
    create_server,
    mask_secret,
)
from orchestrator.privacy import L3Fact
from orchestrator.storage import PostgresStore

LIVE = os.environ.get("ALFRED_LIVE_TESTS") == "1"


class _FakeRedis:
    def __init__(self) -> None:
        self.sets: dict[str, set[str]] = {}
        self.kv: dict[str, str] = {"alfred:gemini:cooldown:gemini-3-flash-preview": "daily_quota"}
        self.zsets: dict[str, list[tuple[float, str]]] = {
            "l1:biuro": [
                (1700000001.0, json.dumps({"ts": 1700000001.0, "speaker": "przemek", "text": "Sprawdź kalendarz na jutro"})),
            ]
        }
        self.stream_entries: list[tuple[str, dict[str, str]]] = []
        self.flushed = False

    def sadd(self, k: str, v: str) -> None:
        self.sets.setdefault(k, set()).add(v)

    def srem(self, k: str, v: str) -> None:
        self.sets.setdefault(k, set()).discard(v)

    def sismember(self, k: str, v: str) -> bool:
        return v in self.sets.get(k, set())

    def smembers(self, k: str) -> set[str]:
        return set(self.sets.get(k, set()))

    def keys(self, pat: str) -> list[str]:
        pfx = pat.rstrip("*")
        all_keys = set(self.kv) | set(self.zsets)
        return sorted(k for k in all_keys if k.startswith(pfx))

    def pipeline(self) -> "_FakeRedis":
        return self

    def execute(self) -> list[Any]:
        return []

    def expire(self, _k: str, _ttl: int) -> bool:
        return True

    def zadd(self, k: str, mapping: dict[str, float]) -> int:
        arr = self.zsets.setdefault(k, [])
        for val, sc in mapping.items():
            arr.append((float(sc), str(val)))
        return len(mapping)

    def zrem(self, k: str, *members: str) -> int:
        arr = self.zsets.get(k, [])
        rm = set(members)
        before = len(arr)
        self.zsets[k] = [(sc, v) for sc, v in arr if v not in rm]
        return before - len(self.zsets[k])

    def zrevrange(self, k: str, start: int, end: int, withscores: bool = False) -> list[Any]:
        items = sorted(self.zsets.get(k, []), key=lambda x: x[0], reverse=True)
        slice_end = None if end < 0 else end + 1
        if withscores:
            return [(val, sc) for sc, val in items[start:slice_end]]
        return [val for _score, val in items[start:slice_end]]

    def zremrangebyscore(self, k: str, min_s: float, _max_s: Any) -> int:
        before = self.zsets.get(k, [])
        after = [(sc, v) for sc, v in before if sc < float(min_s)]
        self.zsets[k] = after
        return len(before) - len(after)

    def ttl(self, k: str) -> int:
        return 120 if k in self.kv else -2

    def get(self, k: str) -> str | None:
        return self.kv.get(k)

    def delete(self, *keys: str) -> int:
        n = 0
        for k in keys:
            if k in self.kv:
                del self.kv[k]
                n += 1
        return n

    def xlen(self, _k: str) -> int:
        return len(self.stream_entries)

    def xadd(self, k: str, fields: dict[str, str], **_kw: Any) -> str:
        self.stream_entries.append((k, dict(fields)))
        return f"1700000000-{len(self.stream_entries)}"

    def xtrim(self, k: str, maxlen: int = 0) -> int:
        if maxlen == 0:
            n = sum(1 for sk, _ in self.stream_entries if sk == k)
            self.stream_entries = [(sk, f) for sk, f in self.stream_entries if sk != k]
            return n
        return 0

    def info(self, _section: str) -> dict[str, Any]:
        return {"used_memory_human": "1.2M"}

    def dbsize(self) -> int:
        return 3

    def flushdb(self) -> None:
        self.flushed = True


class _FakePG:
    def __init__(self) -> None:
        self.purge_calls: list[dict[str, Any]] = []
        self.saved_l1: list[dict[str, Any]] = []
        self.vault_reads: list[dict[str, Any]] = []
        self.l2_search_calls: list[str] = []
        self.saved_l2: list[dict[str, Any]] = []
        self.uncompressed_batches: list[dict[str, Any]] = []
        self.l3_rows = [
            L3Fact(fact_id=1, scope="HOUSEHOLD", content="Romek chodzi do przedszkola Motylki.", owner_id="przemek", category="family"),
            L3Fact(fact_id=2, scope="PRIVATE:przemek", content="TAJNY prezent urodzinowy dla Marty: zegarek.", owner_id="przemek", category="gift"),
            L3Fact(fact_id=3, scope="PRIVATE:marta", content="TAJNY prezent Marty dla Przemka: słuchawki.", owner_id="marta", category="gift"),
        ]

    def load_router_examples(self) -> list[tuple[str, str, str]]:
        return []

    def search_memory_l3(self, q: str, **_kw: Any) -> list[L3Fact]:
        if any(w in (q or "").lower() for w in ("prezent", "sejf", "zegarek", "urodzin")):
            return list(self.l3_rows)
        return [self.l3_rows[0]]

    def log_vault_access(self, **kwargs: Any) -> None:
        self.vault_reads.append(kwargs)

    def recent_l2_summaries(self, **_kw: Any) -> list[dict[str, Any]]:
        return [
            {
                "session_id": r["session_id"],
                "zone": r["zone"],
                "topic": r["state"].get("topic", ""),
                "summary": " ".join(r["state"].get("decisions", [])),
                "updated_at": "2026-12-26T01:00:00+00:00",
            }
            for r in self.saved_l2
        ]

    def search_memory_l2(self, query: str, **_kw: Any) -> list[dict[str, Any]]:
        self.l2_search_calls.append(query)
        return [
            {
                "session_id": "l2:chat:whatsapp:hist1:2026-11-10:1",
                "zone": "chat:whatsapp",
                "topic": "Marta — Remont łazienki",
                "participants": ["Marta", "Przemek"],
                "summary": "Ustalenia: remont łazienki zaczynamy w maju.",
                "updated_at": "2026-11-10T18:00:00+00:00",
            }
        ]

    def fetch_uncompressed_chat_batches(self, **_kw: Any) -> list[dict[str, Any]]:
        return list(self.uncompressed_batches)

    def upsert_l2_state(self, *, session_id: str, zone: str, state: dict[str, Any], embedding: Any = None, scope: str = "HOUSEHOLD") -> None:
        self.saved_l2.append({"session_id": session_id, "zone": zone, "scope": scope, "state": dict(state), "embedding": embedding})

    def mark_messages_compressed_to_l2(self, msg_ids: list[int], _sid: str | None) -> int:
        self.uncompressed_batches = []
        return len(msg_ids)

    def recent_l3_facts(self, **_kw: Any) -> list[L3Fact]:
        return list(self.l3_rows[:1])

    def save_l3_fact_candidate(self, **_kw: Any) -> int:
        return 99

    def set_l3_embedding(self, _fid: int, _emb: Any) -> None:
        pass

    def upsert_kg_entity(self, **_kw: Any) -> None:
        pass

    def upsert_kg_relation(self, **_kw: Any) -> None:
        pass

    def record_kb_job(self, **_kw: Any) -> int:
        return 1

    def fetch_uncompressed_l1_batches(self, **_kw: Any) -> list[dict[str, Any]]:
        return [
            {
                "zone": "biuro",
                "utterances": [
                    {"utterance_id": 101, "zone": "biuro", "speaker": "przemek", "text": "Spotykamy się z Tomkiem w sobotę o 18:00.", "ts": "2026-12-25T10:00:00+00:00"},
                ],
            }
        ] if not getattr(self, "_l1_done", False) else []

    def link_l1_to_l2_session(self, session_id: str, **_kw: Any) -> int:
        self._l1_done = True
        return 1

    def fetch_l2_needing_recompress(self, **_kw: Any) -> list[dict[str, Any]]:
        return []

    def fetch_l2_for_consolidation(self, **_kw: Any) -> list[dict[str, Any]]:
        return self.recent_l2_summaries()

    def mark_l2_consolidated(self, sids: list[str], **_kw: Any) -> int:
        return len(sids)

    def link_l3_to_l2_sources(self, fact_id: int, sids: list[str], **_kw: Any) -> int:
        return len(sids)

    def dreaming_queue_summary(self, *, include_vaults: bool = False) -> dict[str, Any]:
        return {
            "l1_uncompressed_voice": 0 if getattr(self, "_l1_done", False) else 1,
            "l1_linked_to_l2": 1 if getattr(self, "_l1_done", False) else 0,
            "l1_uncompressed_chats": len(self.uncompressed_batches),
            "l2_needs_recompress": 0,
            "l2_pending_l3": len(self.saved_l2),
            "l2_pending_weekly_90d": len(self.saved_l2),
            "l2_total_90d": len(self.saved_l2),
            "l3_linked_sources": 1,
            "recent_jobs": [],
        }

    def delete_recent_l1(self, **_kw: Any) -> int:
        return 2

    def save_l1_utterance(self, **kwargs: Any) -> int:
        ext_uid = kwargs.get("external_utterance_id")
        replace = bool(kwargs.get("replace_on_conflict", False))
        if ext_uid:
            for idx, existing in enumerate(self.saved_l1, start=1):
                if existing.get("external_utterance_id") == ext_uid:
                    if replace:
                        existing.update(kwargs)
                    return idx
        self.saved_l1.append(dict(kwargs))
        return len(self.saved_l1)

    def apply_l1_refinement(self, **kwargs: Any) -> bool:
        ext_uid = kwargs.get("external_utterance_id")
        for existing in self.saved_l1:
            if ext_uid and existing.get("external_utterance_id") == ext_uid:
                existing["text"] = kwargs.get("text_refined", existing.get("text"))
                existing["stt_model_refined"] = kwargs.get("stt_model_refined")
                return True
        return False

    def log_egress(self, _rec: Any) -> None:
        pass

    def log_action(self, **_kw: Any) -> None:
        pass

    def enqueue_router_sample(self, *_a: Any, **_kw: Any) -> None:
        pass

    def admin_memory_stats(self, *, include_vaults: bool = False) -> dict[str, Any]:
        l3_info: dict[str, Any] = {
            "total_public": 1,
            "total_household": 1,
            "total": 3 if include_vaults else 1,
            "confirmed": 1,
            "with_embeddings": 1,
            "earliest": None,
            "latest": None,
            "by_category": [],
        }
        if include_vaults:
            l3_info["vault_przemek"] = 1
            l3_info["vault_marta"] = 1
            l3_info["vault_total"] = 2
        return {
            "vaults_accessible": bool(include_vaults),
            "l1": {"total": 12, "last_24h": 4, "refined": 10, "earliest": None, "latest": None, "by_zone": []},
            "l2": {"total": 3, "household": 3, "with_embeddings": 2, "earliest": None, "latest": None, "by_zone": []},
            "l3": l3_info,
            "kg": {"entities": 2, "relations": 1},
            "messages": {"total_public": 0, "by_platform_kind": [], "digests_total": 0, "digests_action_today": 0},
            "chat_apps": self.admin_chat_apps_stats(include_vaults=include_vaults),
            "router_training": {"pending_queue": 0, "examples": 0},
        }

    def search_messages_archive(self, _q: str, **_kw: Any) -> list[dict[str, Any]]:
        return []

    def recent_message_digests(self, **_kw: Any) -> list[dict[str, Any]]:
        return []

    def save_archived_message(self, **kwargs: Any) -> int | None:
        seen = getattr(self, "_archived_eids", set())
        eid = kwargs.get("external_event_id")
        if eid in seen:
            return None
        seen.add(eid)
        self._archived_eids = seen
        msgs = getattr(self, "archived_messages", [])
        msgs.append(kwargs)
        self.archived_messages = msgs
        return len(msgs)

    def admin_chat_apps_stats(self, *, include_vaults: bool = False) -> dict[str, Any]:
        wa_n = len(getattr(self, "archived_messages", []))
        return {
            "whatsapp": {"platform": "whatsapp", "messages_total": wa_n, "household_count": wa_n, "vault_count": 0, "text_count": wa_n, "voice_count": 0, "image_count": 0, "compressed_count": 0, "uncompressed_count": len(self.uncompressed_batches), "unique_chats": 1 if wa_n else 0, "digests_total": 0, "digests_action_today": 0, "earliest": None, "latest": None, "top_chats": []},
            "messenger": {"platform": "messenger", "messages_total": 0, "household_count": 0, "vault_count": 0, "text_count": 0, "voice_count": 0, "image_count": 0, "compressed_count": 0, "uncompressed_count": 0, "unique_chats": 0, "digests_total": 0, "digests_action_today": 0, "earliest": None, "latest": None, "top_chats": []},
            "signal": {"platform": "signal", "messages_total": 0, "household_count": 0, "vault_count": 0, "text_count": 0, "voice_count": 0, "image_count": 0, "compressed_count": 0, "uncompressed_count": 0, "unique_chats": 0, "digests_total": 0, "digests_action_today": 0, "earliest": None, "latest": None, "top_chats": []},
        }

    def list_archived_chats_with_scopes(self, *, include_vaults: bool = False) -> list[dict[str, Any]]:
        rows = [
            {"platform": "whatsapp", "chat_id": "!prek:alfred.local", "chat_name": "Maple Bear - PreK", "is_group": True, "owner_user_id": "przemek", "scope": "HOUSEHOLD", "messages_count": 5, "compressed_count": 0, "latest": None, "has_override": False},
            {"platform": "whatsapp", "chat_id": "!bogdan:alfred.local", "chat_name": "Bogdan", "is_group": False, "owner_user_id": "przemek", "scope": "PRIVATE:przemek", "messages_count": 3, "compressed_count": 0, "latest": None, "has_override": False},
        ]
        return rows if include_vaults else [r for r in rows if r["scope"] == "HOUSEHOLD"]

    def set_chat_scope_override(self, *, platform: str, chat_id: str, scope: str) -> dict[str, Any]:
        return {"platform": platform, "chat_id": chat_id, "scope": scope, "messages_updated": 3, "digests_updated": 0, "l2_updated": 1, "l3_updated": 0}

    def reclassify_archived_chat_scopes(self, resident_phones: dict[str, str]) -> dict[str, Any]:
        return {"chats_total": 2, "household_chats": 1, "vault_chats": 1, "messages_updated": 8, "l2_updated": 1, "l3_updated": 1}

    def admin_delete_chat_messages(self, *, platform: str, chat_name: str = "", dry_run: bool = True, **_kw: Any) -> dict[str, Any]:
        msgs = getattr(self, "archived_messages", [])
        n = len(msgs)
        if not dry_run:
            self.archived_messages = []
        return {"dry_run": dry_run, "platform": platform, "chat_name": chat_name or None, "messages": n, "digests": 0, "total": n, "chat_logins_preserved": True}

    def admin_bridge_paired_accounts(self) -> dict[str, list[dict[str, Any]]]:
        return {
            "whatsapp": [{"owner": "przemek", "user_mxid": "@przemek:alfred.local", "login_id": "48600", "remote_name": "Przemek", "phone": "+48600", "bridged_chats": 12, "connected": True}],
            "messenger": [],
        }

    def admin_browse_memory(
        self,
        layer: str,
        *,
        include_vaults: bool = False,
        scope_filter: str = "",
        **_kw: Any,
    ) -> list[dict[str, Any]]:
        if layer == "l3":
            all_rows = [
                {"id": 1, "scope": "HOUSEHOLD", "category": "family", "content": "Romek chodzi do przedszkola Motylki.", "flags": []},
                {"id": 2, "scope": "PRIVATE:przemek", "category": "gift", "content": "TAJNY prezent urodzinowy dla Marty: zegarek.", "flags": ["SECRET"]},
            ]
            if not include_vaults:
                return [r for r in all_rows if r["scope"] == "HOUSEHOLD"]
            if scope_filter == "VAULTS":
                return [r for r in all_rows if r["scope"].startswith("PRIVATE:")]
            if scope_filter in ("HOUSEHOLD", "PRIVATE:przemek", "PRIVATE:marta"):
                return [r for r in all_rows if r["scope"] == scope_filter]
            return all_rows
        return []

    def admin_purge_time_range(self, **kwargs: Any) -> dict[str, int]:
        self.purge_calls.append(kwargs)
        return {"l1": 5, "l2": 2, "total": 7}

    def admin_kg_list(self, *, include_vaults: bool = False, **_kw: Any) -> dict[str, Any]:
        ents = list(getattr(self, "kg_entities", [{"entity_id": 1, "kind": "person", "name": "Romek", "aliases": ["syn"], "scope": "HOUSEHOLD"}]))
        if include_vaults:
            ents.append({"entity_id": 99, "kind": "object", "name": "Tajny Zegarek", "aliases": [], "scope": "PRIVATE:przemek"})
        return {
            "entities": ents,
            "relations": getattr(self, "kg_relations", [{"relation_id": 1, "subject_name": "Romek", "predicate": "lubi", "object_name": "Lego", "scope": "HOUSEHOLD", "created_by": "gemma", "confirmed": False}]),
            "vaults_excluded": not include_vaults,
        }

    def admin_kg_create_entity(self, *, kind: str, name: str, aliases: list[str] | None = None) -> dict[str, Any]:
        ent = {"entity_id": 2, "kind": kind, "name": name, "aliases": aliases or [], "scope": "HOUSEHOLD"}
        self.kg_entities = list(self.admin_kg_list()["entities"]) + [ent]
        return ent

    def admin_kg_update_entity(self, entity_id: int, *, kind: str, name: str, aliases: list[str] | None = None, rename_relations: bool = True) -> dict[str, Any]:
        return {"entity_id": entity_id, "kind": kind, "name": name, "aliases": aliases or [], "scope": "HOUSEHOLD", "relations_updated": 1 if rename_relations else 0}

    def admin_kg_delete_entity(self, entity_id: int, *, delete_relations: bool = False) -> dict[str, Any]:
        return {"deleted": True, "entity_id": entity_id, "relations_deleted": 1 if delete_relations else 0}

    def admin_kg_create_relation(self, *, subject_name: str, predicate: str, object_name: str, confirmed: bool = True) -> dict[str, Any]:
        return {"relation_id": 2, "subject_name": subject_name, "predicate": predicate, "object_name": object_name, "scope": "HOUSEHOLD", "created_by": "admin", "confirmed": confirmed}

    def admin_kg_update_relation(self, relation_id: int, *, subject_name: str, predicate: str, object_name: str, confirmed: bool = True) -> dict[str, Any]:
        return {"relation_id": relation_id, "subject_name": subject_name, "predicate": predicate, "object_name": object_name, "scope": "HOUSEHOLD", "created_by": "admin", "confirmed": confirmed}

    def admin_kg_delete_relation(self, relation_id: int) -> bool:
        return relation_id > 0

    def admin_kg_node_context(self, *, name: str, include_vaults: bool = False, limit: int = 12) -> dict[str, Any]:
        facts = [
            {"id": 1, "scope": "HOUSEHOLD", "category": "family", "content": f"Fakt o {name}", "flags": ["RELATIVES"], "hidden_from": [], "known_to": []}
        ]
        if include_vaults:
            facts.append({"id": 2, "scope": "PRIVATE:przemek", "category": "gift", "content": f"Tajny prezent dla {name}", "flags": ["SECRET"], "hidden_from": ["marta"], "known_to": []})
        return {"name": name, "aliases": ["syn"], "l3_facts": facts, "l2_threads": [], "vaults_excluded": not include_vaults}

    def admin_kg_merge_entities(self, *, source_entity_id: int, target_entity_id: int, allow_vaults: bool = False) -> dict[str, Any]:
        if source_entity_id == 99 and not allow_vaults:
            raise PermissionError("Wymaga trybu Debug")
        return {
            "merged_into_id": target_entity_id,
            "merged_into_name": "Romek",
            "removed_entity_id": source_entity_id,
            "removed_entity_name": "Romuś",
            "aliases": ["Romuś", "syn"],
            "relations_updated": 2,
            "duplicates_removed": 1,
        }

    def admin_wipe_all_memory(self, *, dry_run: bool = True, include_vaults: bool = False) -> dict[str, Any]:
        self.last_wipe = {"dry_run": dry_run, "include_vaults": include_vaults}
        return {
            "dry_run": dry_run,
            "counts": {"l1": 12, "l2": 3, "l3_public": 1, "kg_entities": 2, "kg_relations": 1, "messages": 0, "digests": 0, "router_queue": 0, "router_examples": 0, "kb_jobs": 0, "total": 19},
            "vaults_wiped": bool(include_vaults and not dry_run),
            "vaults_untouched": not bool(include_vaults),
            "persons_preserved": True,
            "chat_logins_preserved": True,
        }

    def reclassify_memory_item(
        self,
        *,
        layer: str,
        item_id: Any,
        preset: str | None = None,
        scope: str | None = None,
        flags: list[str] | None = None,
        hidden_from: list[str] | None = None,
        known_to: list[str] | None = None,
        cascade: bool = True,
        dry_run: bool = False,
        allow_vault_source: bool = False,
    ) -> dict[str, Any]:
        from orchestrator.privacy import resolve_visibility_spec, visibility_label_for

        spec = resolve_visibility_spec(preset=preset, scope=scope, flags=flags, hidden_from=hidden_from, known_to=known_to)
        if layer == "l3" and int(item_id) == 2 and not allow_vault_source:
            raise PermissionError("Wymaga trybu Debug")
        return {
            "dry_run": bool(dry_run),
            "layer": layer,
            "item_id": item_id,
            "cascade": bool(cascade),
            "target": {**spec, "label": visibility_label_for(str(spec["scope"]), list(spec["flags"]))},
            "counts": {"l3": 1, "l2": 1 if cascade else 0, "l1": 2 if cascade else 0, "messages": 0, "kg_entities": 0, "kg_relations": 0},
            "total": 4 if cascade else 1,
            "affected": {"l3": [{"id": item_id}], "l2": [{"session_id": "l2:test"}] if cascade else [], "l1": [], "messages": 0, "kg_relations": 0},
        }

    def admin_memory_lineage(
        self,
        *,
        layer: str,
        item_id: Any,
        include_vaults: bool = False,
        limit: int = 80,
    ) -> dict[str, Any]:
        tok = f"fact:{item_id}" if layer == "l3" else f"session:{item_id}"
        return {
            "layer": layer,
            "item": {"id": item_id, "scope": "HOUSEHOLD", "content": "Fakt testowy", "topic": "Wątek testowy"},
            "l2_threads": [{"session_id": "l2:biuro:1", "zone": "biuro", "topic": "Wątek testowy"}] if layer == "l3" else [],
            "l1_utterances": [{"id": 10, "zone": "biuro", "speaker": "przemek", "text": "Surowa wypowiedź L1"}],
            "chat_messages": [{"id": 20, "platform": "whatsapp", "chat_name": "Przedszkole", "content": "Wiadomość WA"}],
            "digests": [{"id": 30, "platform": "whatsapp", "summary": "Streszczenie WA"}],
            "l3_facts": [{"id": 1, "content": "Fakt testowy"}] if layer == "l2" else [],
            "filter_token": tok,
            "counts": {"l2": 1 if layer == "l3" else 0, "l1": 1, "messages": 1, "digests": 1, "l3": 1 if layer == "l2" else 0},
        }

    def admin_recent_audit(self, *, include_vault_log: bool = False, **_kw: Any) -> dict[str, list[dict[str, Any]]]:
        out: dict[str, list[dict[str, Any]]] = {"egress_log": [], "actions_log": [], "kb_jobs": [], "bridge_health": []}
        if include_vault_log:
            out["vault_access_log"] = [
                {"ts": "2026-12-26T10:00:00+00:00", "requester": "przemek", "vault_owner": "przemek", "mode": "SOLO_PRZEMEK", "channel": "public", "fact_id": 2, "allowed": True, "reason": "ok"}
            ]
        return out


class _FakeBridges:
    def __init__(self) -> None:
        self.purge_calls: list[dict[str, Any]] = []

    def signal_status(self) -> dict[str, Any]:
        return {"ok": True, "accounts": ["+48600111222"], "about": {"version": "0.102", "mode": "json-rpc"}}

    def signal_qr_data_url(self, device_name: str = "alfred") -> dict[str, Any]:
        return {"qr_data_url": "data:image/png;base64,iVBORw0KGgo=", "device_name": device_name}

    def accept_bridge_invites(self) -> dict[str, Any]:
        return {"joined_total": 0, "by_user": {}}

    def purge_chat_logins(self, **kwargs: Any) -> dict[str, Any]:
        self.purge_calls.append(kwargs)
        r = kwargs.get("redis_client")
        cleared = 0
        if r is not None and kwargs.get("clear_sync_tokens"):
            for u in kwargs.get("users", []):
                cleared += int(r.delete(f"alfred:matrix:sync_token:{u}"))
        return {
            "platforms": kwargs.get("platforms", []),
            "users": kwargs.get("users", []),
            "results": {p: {"status": "logout_sent"} for p in kwargs.get("platforms", [])},
            "sync_tokens_cleared": cleared,
            "memory_preserved": True,
        }


class _FakeGemini:
    api_key = "fake-test-key"
    thinking_level = "MINIMAL"
    use_google_search = False
    last_used_model = "gemini-3.1-flash-lite"

    def __init__(self) -> None:
        self.received_prompts: list[str] = []

    def stream_skill(self, skill_name: str, inputs: dict[str, Any], **_kw: Any):
        self.received_prompts.append(json.dumps(inputs, ensure_ascii=False))
        yield "Stolicą Australii jest Canberra. "
        yield "Leży między Sydney a Melbourne."


class TestAdminConsoleUnit(unittest.TestCase):
    def test_env_config_manager_masks_secrets_and_preserves_untouched_keys(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env_p = Path(td) / ".env"
            env_p.write_text(
                "# Comment preserved\n"
                "GEMINI_API_KEY=AIzaSySecret123456789\n"
                "HA_URL=http://172.23.0.10:8123\n"
                "HA_TOKEN=\n"
                "MATRIX_SYNC_ACCOUNTS=przemek:super_secret_matrix_token\n"
                "POSTGRES_PASSWORD=never_touch_me\n",
                encoding="utf-8",
            )
            mgr = EnvConfigManager(env_p)
            view = {x["key"]: x for x in mgr.get_public_view()}
            self.assertEqual(view["GEMINI_API_KEY"]["value"], mask_secret("AIzaSySecret123456789"))
            self.assertNotIn("Secret123456789", view["GEMINI_API_KEY"]["value"])
            self.assertTrue(view["GEMINI_API_KEY"]["is_set"])
            self.assertFalse(view["MATRIX_SYNC_ACCOUNTS"]["editable"])

            # Submitting masked GEMINI_API_KEY must NOT overwrite real key; updating HA_URL + HA_TOKEN must work
            updated = mgr.update(
                {
                    "GEMINI_API_KEY": view["GEMINI_API_KEY"]["value"],
                    "HA_URL": "http://172.23.0.11:8123",
                    "HA_TOKEN": "new_ha_token_xyz",
                    "MATRIX_SYNC_ACCOUNTS": "hacked",  # read-only -> ignored
                }
            )
            self.assertEqual(updated, ["HA_TOKEN", "HA_URL"])
            raw = env_p.read_text(encoding="utf-8")
            self.assertIn("GEMINI_API_KEY=AIzaSySecret123456789", raw)
            self.assertIn("HA_URL=http://172.23.0.11:8123", raw)
            self.assertIn("HA_TOKEN=new_ha_token_xyz", raw)
            self.assertIn("MATRIX_SYNC_ACCOUNTS=przemek:super_secret_matrix_token", raw)
            self.assertIn("# Comment preserved", raw)

            with self.assertRaises(ValueError):
                mgr.update({"HA_URL": "http://bad\nINJECT=1"})

    def test_docker_client_blocks_non_whitelisted_restarts(self) -> None:
        dc = DockerUnixClient("/nonexistent/docker.sock")
        for protected in ("postgres", "redis", "bocian", "webui", "admin-ui"):
            with self.assertRaises(PermissionError):
                dc.restart_service(protected)

    def test_admin_http_api_vault_isolation_purge_and_full_flow_chat_mocked_gemini(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env_p = Path(td) / ".env"
            env_p.write_text(
                f"GEMINI_API_KEY=test_key_1234567890\nALFRED_VOICEPRINTS_FILE={Path(td) / 'voiceprints' / 'profiles.json'}\n",
                encoding="utf-8",
            )
            fake_pg = _FakePG()
            fake_gem = _FakeGemini()
            fake_r = _FakeRedis()
            fake_r.kv["alfred:matrix:sync_token:przemek"] = "s123_tok"
            fake_bridges = _FakeBridges()

            fake_tts = MockTTSBackend()
            fake_stt = MockSTTBackend(model_name="mock-parakeet", fn=lambda _pcm: ("Włącz światło w biurze.", 0.96))

            ctx = AlfredAdminContext(
                pg=fake_pg,  # type: ignore[arg-type]
                env_path=env_p,
                docker=DockerUnixClient("/nonexistent/docker.sock"),
                gemini=fake_gem,  # type: ignore[arg-type]
                bridges=fake_bridges,  # type: ignore[arg-type]
                tts_backend=fake_tts,
                stt_backend=fake_stt,
                enable_embedder=False,
            )
            ctx.privacy_store._r = fake_r
            ctx.redis_l1._r = fake_r
            ctx.l1_stream._r = fake_r

            srv = create_server(ctx, host="127.0.0.1", port=0)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            base = f"http://127.0.0.1:{port}"
            try:
                def get_json(path: str) -> dict[str, Any]:
                    with urllib.request.urlopen(base + path, timeout=5) as r:
                        return json.loads(r.read().decode("utf-8"))

                def post_json(path: str, body: dict[str, Any]) -> dict[str, Any]:
                    req = urllib.request.Request(
                        base + path,
                        data=json.dumps(body).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=10) as r:
                        return json.loads(r.read().decode("utf-8"))

                # 1. Health & Memory stats report vaults_accessible=False, debug_mode=False
                h = get_json("/health")
                self.assertFalse(h["vaults_accessible"])
                self.assertFalse(h["debug_mode"])
                self.assertFalse(get_json("/api/memory/stats")["vaults_accessible"])

                # 1b. In normal mode (debug_mode=False), raw memory browsing & lineage MUST be blocked (HTTP 403)
                for dbg_path in ("/api/memory/browse?layer=l1", "/api/debug/memory/browse?layer=l3", "/api/debug/memory/lineage?layer=l3&id=1", "/api/debug/redis-l1"):
                    with self.assertRaises(urllib.error.HTTPError) as dbg_err:
                        get_json(dbg_path)
                    self.assertEqual(dbg_err.exception.code, 403)

                # 1c. Enabling debug_mode unlocks L1/L2/L3 + personal vaults (PRIVATE:*) browsing, lineage & scope filters!
                ctx.debug_mode = True
                lin_l3 = get_json("/api/debug/memory/lineage?layer=l3&id=1")
                self.assertEqual(lin_l3["filter_token"], "fact:1")
                self.assertEqual(lin_l3["counts"]["l2"], 1)
                self.assertEqual(lin_l3["counts"]["l1"], 1)
                self.assertEqual(lin_l3["counts"]["messages"], 1)
                lin_l2 = get_json("/api/debug/memory/lineage?layer=l2&id=l2:biuro:1")
                self.assertEqual(lin_l2["filter_token"], "session:l2:biuro:1")
                self.assertEqual(lin_l2["counts"]["l3"], 1)
                self.assertTrue(get_json("/health")["debug_mode"])
                self.assertTrue(get_json("/health")["vaults_accessible"])
                self.assertTrue(get_json("/api/memory/stats")["vaults_accessible"])
                l3_dbg = get_json("/api/debug/memory/browse?layer=l3")
                self.assertTrue(l3_dbg["debug_mode"])
                self.assertTrue(l3_dbg["vaults_included"])
                self.assertEqual(len(l3_dbg["rows"]), 2)
                self.assertIn("TAJNY", json.dumps(l3_dbg))
                l3_vaults_only = get_json("/api/debug/memory/browse?layer=l3&scope=VAULTS")
                self.assertEqual(len(l3_vaults_only["rows"]), 1)
                self.assertEqual(l3_vaults_only["rows"][0]["scope"], "PRIVATE:przemek")
                l3_hh_only = get_json("/api/debug/memory/browse?layer=l3&scope=HOUSEHOLD")
                self.assertEqual(len(l3_hh_only["rows"]), 1)
                self.assertNotIn("TAJNY", json.dumps(l3_hh_only))
                audit_dbg = get_json("/api/audit")
                self.assertIn("vault_access_log", audit_dbg)
                rl1_dbg = get_json("/api/debug/redis-l1")
                self.assertTrue(rl1_dbg["debug_mode"])
                self.assertEqual(len(rl1_dbg["rows"]), 1)
                self.assertEqual(rl1_dbg["rows"][0]["zone"], "biuro")
                self.assertIn("kalendarz", rl1_dbg["rows"][0]["text"])
                rl1_via_browse = get_json("/api/debug/memory/browse?layer=redis_l1&q=kalendarz")
                self.assertEqual(len(rl1_via_browse["rows"]), 1)
                ctx.debug_mode = False
                # In normal mode, /api/kg?include_vaults=1 MUST STILL exclude vaults!
                kg_norm_attempt = get_json("/api/kg?include_vaults=1")
                self.assertTrue(kg_norm_attempt["vaults_excluded"])
                self.assertNotIn("Tajny Zegarek", json.dumps(kg_norm_attempt))

                # 2. Full-Flow Chat through mocked Gemini: safe general question + PII scrub
                ctx.debug_mode = True
                chat_res = post_json(
                    "/api/chat",
                    {
                        "question": "Jaka jest stolica Australii? Mój numer +48 601-234-567",
                        "speaker": "przemek",
                        "zone": "biuro",
                        "house_mode": "SOLO_PRZEMEK",
                    },
                )
                self.assertEqual(chat_res["backend"], "gemini")
                self.assertEqual(chat_res["model_used"], "gemini-3.1-flash-lite")
                self.assertFalse(chat_res["vault_used"])
                self.assertEqual(chat_res["l3_used"], 1)
                self.assertIn("debug_context", chat_res)
                self.assertEqual(len(chat_res["debug_context"]["l3_facts"]), 1)
                self.assertFalse(chat_res["saved_to_memory"])
                self.assertEqual(chat_res["memory_save"]["reason"], "disabled")
                self.assertEqual(len(fake_pg.saved_l1), 0)
                self.assertEqual(len(fake_r.stream_entries), 0)
                self.assertIn("<PHONE_1>", chat_res["pii_masked"])
                self.assertIn("Canberra", chat_res["text"])
                # Normal general query MUST NOT trigger historical L2 DB search (0 extra latency!)
                self.assertFalse(chat_res["past_l2_triggered"])
                self.assertEqual(chat_res["historical_l2_used"], 0)
                self.assertEqual(fake_pg.l2_search_calls, [])
                for sent_payload in fake_gem.received_prompts:
                    self.assertNotIn("TAJNY prezent", sent_payload)

                # 2z. Past-recall query MUST trigger historical L2 search and stay 100% local (Bocian, 0 Gemini!)
                gem_before_l2 = len(fake_gem.received_prompts)
                with patch("orchestrator.turn_handler.stream_openai_sse", return_value=iter(["Ustaliliście start remontu łazienki w maju."])):
                    past_res = post_json(
                        "/api/chat",
                        {
                            "question": "Co ustaliliśmy w zeszłym miesiącu o remoncie łazienki?",
                            "speaker": "przemek",
                            "zone": "biuro",
                            "house_mode": "SOLO_PRZEMEK",
                        },
                    )
                self.assertTrue(past_res["past_l2_triggered"])
                self.assertEqual(past_res["historical_l2_used"], 1)
                self.assertEqual(len(fake_pg.l2_search_calls), 1)
                self.assertEqual(past_res["backend"], "bocian")
                self.assertEqual(len(fake_gem.received_prompts), gem_before_l2)
                self.assertTrue(past_res["debug_context"]["past_l2_triggered"])
                self.assertEqual(len(past_res["debug_context"]["past_l2_hits"]), 1)

                # 2zz. On-demand chat archive -> L2/L3 compression endpoint (/api/bridges/compress)
                fake_pg.uncompressed_batches = [
                    {
                        "platform": "whatsapp",
                        "chat_id": "!r_compress:alfred.local",
                        "chat_name": "Tomek",
                        "is_group": False,
                        "owner_user_id": "przemek",
                        "messages": [
                            {"msg_id": 77, "platform": "whatsapp", "chat_id": "!r_compress:alfred.local", "chat_name": "Tomek", "sender_name": "Tomek", "content": "Spotkamy się w sobotę o 18:00 w pizzerii.", "sent_at": "2026-12-20T12:00:00+00:00"},
                        ],
                    }
                ]
                def _fake_compress_skill(skill_name: str, _inputs: dict[str, Any], **_kw: Any) -> dict[str, Any]:
                    if skill_name == "l2-update":
                        return {"choices": [{"message": {"content": json.dumps({"zone": "chat:whatsapp", "participants": ["Tomek"], "topic": "Kolacja w sobotę", "decisions": ["Spotkanie w sobotę o 18:00 w pizzerii."], "tasks": [], "open_questions": [], "positions": []}, ensure_ascii=False)}}]}
                    return {"choices": [{"message": {"content": json.dumps({"new_facts": [{"content": "Spotkanie z Tomkiem w pizzerii w sobotę o 18:00.", "about": "Tomek", "category": "events", "scope": "HOUSEHOLD", "secret_cue": None}], "updates": [], "entities": [{"name": "Tomek", "kind": "person", "aliases": []}], "relations": []}, ensure_ascii=False)}}]}

                with patch.object(ctx.llm, "run_skill", side_effect=_fake_compress_skill):
                    comp_res = post_json("/api/bridges/compress", {"max_batches": 4, "run_l3": True})
                self.assertEqual(comp_res["batches_processed"], 1)
                self.assertEqual(comp_res["l2_sessions_created"], 1)
                self.assertEqual(comp_res["l3"]["new_facts"], 1)
                self.assertEqual(comp_res["remaining_uncompressed"], 0)

                # 2zzz. Manual Dreaming triggers API (GET /api/dreaming/status + L1->L2, L2->L3, Weekly Gemma & Qwen swap)
                d_stat0 = get_json("/api/dreaming/status")
                self.assertFalse(d_stat0["job"]["running"])
                self.assertIn("l1_uncompressed_voice", d_stat0["queues"])

                def _fake_dreaming_skill(skill_name: str, _inputs: dict[str, Any], **_kw: Any) -> dict[str, Any]:
                    if skill_name == "l2-update":
                        return {"choices": [{"message": {"content": json.dumps({"zone": "biuro", "participants": ["przemek"], "topic": "Spotkanie sobota", "decisions": ["Spotkanie z Tomkiem w sobotę o 18:00."], "tasks": [], "open_questions": [], "positions": []}, ensure_ascii=False)}}]}
                    if skill_name == "weekly-dreaming":
                        return {"choices": [{"message": {"content": json.dumps({"new_facts": [], "updates": [], "entity_merges": [], "relations": []}, ensure_ascii=False)}}]}
                    return {"choices": [{"message": {"content": json.dumps({"new_facts": [{"content": "Spotkanie z Tomkiem w sobotę o 18:00.", "about": "Tomek", "category": "events", "scope": "HOUSEHOLD", "secret_cue": None, "source_l2_refs": [1]}], "updates": [], "entities": [], "relations": []}, ensure_ascii=False)}}]}

                with patch.object(ctx.llm, "run_skill", side_effect=_fake_dreaming_skill):
                    r_l1 = post_json("/api/dreaming/l1-to-l2", {"max_batches": 4, "include_chats": False, "sync": True})
                    self.assertEqual(r_l1["job"]["status"], "done")
                    self.assertEqual(r_l1["job"]["result"]["voice_l2_created"], 1)

                    r_l2 = post_json("/api/dreaming/l2-to-l3", {"lookback_days": 7, "force": False, "sync": True})
                    self.assertEqual(r_l2["job"]["status"], "done")
                    self.assertEqual(r_l2["job"]["result"]["new_facts"], 1)
                    self.assertEqual(r_l2["job"]["result"]["l3_links_created"], 1)

                    r_wk = post_json("/api/dreaming/weekly", {"lookback_days": 90, "engine": "gemma", "sync": True})
                    self.assertEqual(r_wk["job"]["status"], "done")
                    self.assertEqual(r_wk["job"]["engine"], "gemma")

                with patch.object(ctx.docker, "run_weekly_qwen_swap", return_value={"exit_code": 0, "engine": "qwen-flash", "output_tail": "ok"}) as mock_swap:
                    r_qwen = post_json(
                        "/api/dreaming/weekly",
                        {"date_from": "2026-01-01", "date_to": "2026-06-30", "engine": "qwen-flash", "sync": True},
                    )
                    self.assertEqual(r_qwen["job"]["status"], "done")
                    self.assertEqual(r_qwen["job"]["engine"], "qwen-flash")
                    self.assertEqual(r_qwen["job"]["date_from"], "2026-01-01")
                    self.assertEqual(r_qwen["job"]["date_to"], "2026-06-30")
                    sw_env = mock_swap.call_args.kwargs.get("env_overrides") or {}
                    self.assertEqual(sw_env.get("DREAMING_ACTION"), "weekly")
                    self.assertEqual(sw_env.get("DREAMING_DATE_FROM"), "2026-01-01")
                    self.assertEqual(sw_env.get("DREAMING_DATE_TO"), "2026-06-30")
                    self.assertEqual(sw_env.get("DREAMING_SKIP_LOCK"), "1")

                # Verify /api/dreaming/status exposes model catalog + /api/dreaming/full & custom date validation
                d_stat = get_json("/api/dreaming/status")
                model_ids = [m["id"] for m in d_stat.get("models") or []]
                self.assertEqual(model_ids, ["gemma", "bocian", "qwen-flash", "gemini"])
                with patch.object(ctx.llm, "run_skill", side_effect=_fake_dreaming_skill) as mock_run:
                    r_full = post_json(
                        "/api/dreaming/full",
                        {"all_time": True, "engine": "bocian", "include_chats": False, "force": True, "sync": True},
                    )
                    self.assertEqual(r_full["job"]["status"], "done")
                    self.assertEqual(r_full["job"]["engine"], "bocian")
                    self.assertTrue(r_full["job"]["all_time"])
                    self.assertIn("Wszystko", r_full["job"]["range_label"])
                    self.assertTrue(any(c.kwargs.get("slot_override") == "continuous" for c in mock_run.call_args_list))
                with self.assertRaises(urllib.error.HTTPError) as bad_dt:
                    post_json("/api/dreaming/l2-to-l3", {"date_from": "2026-10-01", "date_to": "2026-09-01", "sync": True})
                self.assertEqual(bad_dt.exception.code, 400)

                # 2a. Vault usage in Admin Web Chat MUST follow real HouseMode & channel rules!
                #     - SOLO_PRZEMEK + public: unlocks PRIVATE:przemek, forces LOCAL Bocian (0 Gemini!),
                #       logs vault_access_log, and NEVER dumps raw vault text into debug_context!
                gem_calls_before = len(fake_gem.received_prompts)
                with patch("orchestrator.turn_handler.stream_openai_sse", return_value=iter(["Masz zapisany zegarek dla Marty."])):
                    solo_vault = post_json(
                        "/api/chat",
                        {
                            "question": "Co mam w moim prywatnym sejfie o prezencie dla Marty?",
                            "speaker": "przemek",
                            "zone": "biuro",
                            "house_mode": "SOLO_PRZEMEK",
                            "channel": "public",
                        },
                    )
                self.assertEqual(solo_vault["backend"], "bocian")
                self.assertEqual(len(fake_gem.received_prompts), gem_calls_before)  # ZERO cloud egress!
                self.assertTrue(solo_vault["vault_used"])
                self.assertTrue(solo_vault["sensitive_context_downgrade"])
                self.assertGreaterEqual(len(fake_pg.vault_reads), 1)
                self.assertEqual(fake_pg.vault_reads[-1]["owner_id"], "przemek")
                # In debug_mode, rich debug_context includes timings, privacy scopes, router diagnostics, and unlocked vault details
                dbg = solo_vault["debug_context"]
                self.assertIn("timings_ms", dbg)
                self.assertIn("PRIVATE:przemek", dbg["privacy"]["allowed_scopes"])
                self.assertIn("vault_or_sensitive_l3", dbg["router"]["downgrade_reasons"])
                self.assertTrue(any(f["is_vault"] for f in dbg["context_injected"]["l3_allowed"]))
                self.assertTrue(any(f["scope"] == "PRIVATE:marta" for f in dbg["context_injected"]["l3_withheld"]))
                self.assertIn("prompt_facts_preview", dbg["context_injected"])

                #     - FAMILY + public: PRIVATE:przemek MUST be withheld (vault_used=False, vault_withheld=True)!
                with patch("orchestrator.turn_handler.stream_openai_sse", return_value=iter(["Szczegóły wyślę na Signal."])):
                    fam_blocked = post_json(
                        "/api/chat",
                        {
                            "question": "Co mam w moim prywatnym sejfie o prezencie dla Marty?",
                            "speaker": "przemek",
                            "zone": "salon",
                            "house_mode": "FAMILY",
                            "channel": "public",
                        },
                    )
                self.assertFalse(fam_blocked["vault_used"])
                self.assertTrue(fam_blocked["vault_withheld"])
                self.assertIsNotNone(fam_blocked["private_channel_note"])
                self.assertEqual(fam_blocked["debug_context"]["privacy"]["allowed_scopes"], ["HOUSEHOLD"])
                self.assertGreaterEqual(len(fam_blocked["debug_context"]["context_injected"]["l3_withheld"]), 1)

                #     - FAMILY + channel="private" (Signal 1:1): unlocks ONLY requester's vault (PRIVATE:przemek),
                #       keeps PRIVATE:marta withheld, forces LOCAL Bocian!
                with patch("orchestrator.turn_handler.stream_openai_sse", return_value=iter(["Na Signal: zegarek."])):
                    priv_ch = post_json(
                        "/api/chat",
                        {
                            "question": "Jaki prezent zapisałem dla Marty?",
                            "speaker": "przemek",
                            "zone": "salon",
                            "house_mode": "FAMILY",
                            "channel": "private",
                        },
                    )
                self.assertEqual(priv_ch["backend"], "bocian")
                self.assertTrue(priv_ch["vault_used"])
                self.assertTrue(priv_ch["vault_withheld"])  # PRIVATE:marta still withheld!
                self.assertEqual(priv_ch["channel"], "private")
                self.assertEqual(len(fake_gem.received_prompts), gem_calls_before)  # ZERO cloud egress!
                ctx.debug_mode = False

                # 2b. Optional chat memory persistence: save_to_memory=True writes L1 PG + stream:l1_transcripts
                mem_on = post_json(
                    "/api/chat",
                    {
                        "question": "Jaka jest stolica Australii?",
                        "speaker": "przemek",
                        "zone": "biuro",
                        "house_mode": "SOLO_PRZEMEK",
                        "save_to_memory": True,
                    },
                )
                self.assertTrue(mem_on["saved_to_memory"])
                self.assertEqual(mem_on["memory_save"]["reason"], "saved_to_l1_pipeline")
                self.assertEqual(len(fake_pg.saved_l1), 1)
                self.assertEqual(fake_pg.saved_l1[0]["node_id"], "admin-web-chat")
                self.assertEqual(fake_pg.saved_l1[0]["speaker"], "przemek")
                self.assertEqual(len(fake_r.stream_entries), 1)
                self.assertEqual(fake_r.stream_entries[0][0], "stream:l1_transcripts")

                # 2c. save_to_memory=True MUST still respect PRIVATE_MODE / REMOTE_AUDIENCE & F16 privacy_cmd!
                mem_priv = post_json(
                    "/api/chat",
                    {
                        "question": "Alfred, zapomnij ostatnią minutę",
                        "speaker": "przemek",
                        "zone": "biuro",
                        "save_to_memory": True,
                    },
                )
                self.assertFalse(mem_priv["saved_to_memory"])
                self.assertEqual(mem_priv["memory_save"]["reason"], "privacy_cmd_skipped")
                self.assertEqual(len(fake_pg.saved_l1), 1)

                mem_remote = post_json(
                    "/api/chat",
                    {
                        "question": "Jaka jest stolica Australii?",
                        "speaker": "przemek",
                        "zone": "biuro",
                        "remote_audience": True,
                        "save_to_memory": True,
                    },
                )
                self.assertFalse(mem_remote["saved_to_memory"])
                self.assertEqual(mem_remote["memory_save"]["reason"], "privacy_blocked")
                self.assertEqual(len(fake_pg.saved_l1), 1)

                # 3. Resident-Only Wake denied for romek
                denied = post_json("/api/chat", {"question": "Włącz światło", "speaker": "romek", "zone": "salon"})
                self.assertTrue(denied["denied"])
                self.assertEqual(denied["route"], "WAKE_DENIED")

                # 4. Date-Range Purge: preview -> reject without confirm -> execute with confirm
                now = dt.datetime.now(dt.timezone.utc)
                start_iso = (now - dt.timedelta(hours=1)).isoformat()
                end_iso = now.isoformat()
                prev = post_json("/api/memory/purge/preview", {"start": start_iso, "end": end_iso, "layers": ["l1", "l2"]})
                self.assertTrue(prev["dry_run"])
                self.assertTrue(prev["vaults_untouched"])
                self.assertEqual(prev["counts"]["total"], 7)

                with self.assertRaises(urllib.error.HTTPError) as ctx_err:
                    post_json("/api/memory/purge", {"start": start_iso, "end": end_iso, "layers": ["l1"]})
                self.assertEqual(ctx_err.exception.code, 400)

                done = post_json(
                    "/api/memory/purge",
                    {"start": start_iso, "end": end_iso, "layers": ["l1", "l2"], "confirm": True},
                )
                self.assertFalse(done["dry_run"])
                self.assertTrue(done["vaults_untouched"])
                self.assertTrue(done["redis_l1_flushed"])
                self.assertTrue(fake_r.flushed)

                # 5. Cooldown reset
                cd_res = post_json("/api/gemini/reset-cooldowns", {})
                self.assertEqual(cd_res["cleared"], 1)

                # 6. Knowledge Graph CRUD (available in normal mode too, strictly vault-free)
                kg = get_json("/api/kg")
                self.assertTrue(kg["vaults_excluded"])
                self.assertEqual(len(kg["entities"]), 1)
                ent_c = post_json("/api/kg/entity/save", {"kind": "person", "name": "dr Kaczmarek", "aliases": "okulista, lekarz"})
                self.assertEqual(ent_c["entity"]["aliases"], ["okulista", "lekarz"])
                ent_u = post_json("/api/kg/entity/save", {"entity_id": 2, "kind": "person", "name": "dr Jan Kaczmarek", "aliases": ["okulista"], "rename_relations": True})
                self.assertEqual(ent_u["entity"]["relations_updated"], 1)
                rel_c = post_json("/api/kg/relation/save", {"subject_name": "Romek", "predicate": "ma wizytę u", "object_name": "dr Jan Kaczmarek", "confirmed": True})
                self.assertTrue(rel_c["relation"]["confirmed"])
                rel_u = post_json("/api/kg/relation/save", {"relation_id": 2, "subject_name": "Romek", "predicate": "leczy się u", "object_name": "dr Jan Kaczmarek", "confirmed": False})
                self.assertFalse(rel_u["relation"]["confirmed"])
                self.assertTrue(post_json("/api/kg/relation/delete", {"relation_id": 2})["deleted"])
                self.assertTrue(post_json("/api/kg/entity/delete", {"entity_id": 2, "delete_relations": True})["deleted"])

                # 7. Wipe ALL memory (preserves chat logins & persons, requires confirm_phrase="USUN")
                w_prev = post_json("/api/memory/wipe-all/preview", {})
                self.assertTrue(w_prev["dry_run"])
                self.assertTrue(w_prev["chat_logins_preserved"])
                self.assertEqual(w_prev["counts"]["total"], 19)

                with self.assertRaises(urllib.error.HTTPError) as w_err:
                    post_json("/api/memory/wipe-all", {"confirm": True, "confirm_phrase": "WRONG"})
                self.assertEqual(w_err.exception.code, 400)

                w_exec = post_json("/api/memory/wipe-all", {"confirm": True, "confirm_phrase": "USUN"})
                self.assertFalse(w_exec["dry_run"])
                self.assertTrue(w_exec["chat_logins_preserved"])
                self.assertTrue(w_exec["persons_preserved"])
                self.assertTrue(w_exec["vaults_untouched"])
                self.assertTrue(w_exec["redis_l1_flushed"])
                self.assertEqual(len(fake_r.stream_entries), 0)
                # Sync token for Matrix bridge MUST still exist after memory wipe!
                self.assertIn("alfred:matrix:sync_token:przemek", fake_r.kv)

                # 8. Separate Chat App Logins Purge (requires confirm_phrase="WYLOGUJ", preserves memory)
                with self.assertRaises(urllib.error.HTTPError) as l_err:
                    post_json("/api/bridges/logins/purge", {"confirm": True, "confirm_phrase": "NOPE"})
                self.assertEqual(l_err.exception.code, 400)

                l_exec = post_json(
                    "/api/bridges/logins/purge",
                    {"platforms": ["whatsapp", "messenger", "signal"], "users": ["przemek"], "confirm": True, "confirm_phrase": "WYLOGUJ"},
                )
                self.assertTrue(l_exec["memory_preserved"])
                self.assertEqual(l_exec["sync_tokens_cleared"], 1)
                self.assertNotIn("alfred:matrix:sync_token:przemek", fake_r.kv)
                self.assertEqual(len(fake_bridges.purge_calls), 1)

                # 9. Paired accounts summary, per-chat scope endpoints, WhatsApp export import, and per-platform message delete
                accs = get_json("/api/bridges/accounts")
                self.assertEqual(accs["whatsapp"]["paired_count"], 1)
                self.assertEqual(accs["signal"]["paired_count"], 1)
                self.assertIn("resident_phones", accs)
                sc_upd = post_json("/api/bridges/chat-scope", {"platform": "whatsapp", "chat_id": "!bogdan:alfred.local", "scope": "PRIVATE:przemek"})
                self.assertEqual(sc_upd["scope"], "PRIVATE:przemek")
                recl = post_json("/api/bridges/reclassify-scopes", {})
                self.assertEqual(recl["vault_chats"], 1)
                imp = post_json(
                    "/api/bridges/whatsapp/import",
                    {
                        "filename": "Tomek.txt",
                        "chat_name": "Tomek",
                        "text": "24.12.2024, 10:00 - Tomek: Spotkajmy się o 18.\n24.12.2024, 10:01 - Przemek: Super!\n",
                    },
                )
                self.assertEqual(imp["saved_new"], 2)
                del_prev = post_json("/api/memory/messages/delete/preview", {"platform": "whatsapp"})
                self.assertEqual(del_prev["messages"], 2)
                del_exec = post_json("/api/memory/messages/delete", {"platform": "whatsapp", "confirm": True})
                self.assertEqual(del_exec["messages"], 2)
                self.assertTrue(del_exec["chat_logins_preserved"])

                # 10. Local Polish Voice I/O: /api/audio/status, /api/audio/tts, /api/audio/stt, and SSE voice_reply
                import base64
                ast = get_json("/api/audio/status")
                self.assertTrue(ast["tts_available"])
                self.assertTrue(ast["stt_available"])

                tts_res = post_json("/api/audio/tts", {"text": "Cześć Przemek, wszystko działa."})
                wav_raw = base64.b64decode(tts_res["wav_b64"])
                self.assertTrue(wav_raw.startswith(b"RIFF") and b"WAVE" in wav_raw[:16])

                with patch("orchestrator.admin_server.decode_audio_bytes_to_pcm16", return_value=b"\x01\x00" * 1600):
                    stt_res = post_json("/api/audio/stt", {"audio_b64": base64.b64encode(wav_raw).decode("ascii")})
                self.assertEqual(stt_res["text"], "Włącz światło w biurze.")
                self.assertGreater(stt_res["confidence"], 0.9)

                # SSE streaming chat with voice_reply=True emits sentence + audio (base64 WAV) + done events!
                sse_req = urllib.request.Request(
                    base + "/api/chat/stream",
                    data=json.dumps({
                        "question": "Jaka jest stolica Australii?",
                        "speaker": "przemek",
                        "zone": "biuro",
                        "voice_reply": True,
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(sse_req, timeout=10) as sr:
                    sse_txt = sr.read().decode("utf-8")
                self.assertIn("event: sentence", sse_txt)
                self.assertIn("event: audio", sse_txt)
                self.assertIn("event: done", sse_txt)
                self.assertGreaterEqual(len(fake_tts.calls), 2)

                # 10b. Admin Web Chat anti-silence fillers (1:1 parity with VoiceWorker!):
                #      - Slow LLM (> filler_delay_ms) -> emits pre-cached `event: filler` (base64 WAV) BEFORE `event: sentence`!
                #      - Fast LLM (< filler_delay_ms) -> cancels timer, NO `event: filler`!
                #      - Denied speaker (romek) -> NEVER emits `event: filler`!
                ctx.debug_mode = True
                self.assertEqual(ctx.preload_fillers(), 3)

                def _parse_sse(raw_sse: str) -> list[tuple[str, dict[str, Any]]]:
                    evts: list[tuple[str, dict[str, Any]]] = []
                    for blk in raw_sse.split("\n\n"):
                        if not blk.strip():
                            continue
                        ev_name, data_s = "message", ""
                        for ln in blk.splitlines():
                            if ln.startswith("event:"):
                                ev_name = ln[6:].strip()
                            elif ln.startswith("data:"):
                                data_s += ln[5:].strip()
                        if data_s:
                            evts.append((ev_name, json.loads(data_s)))
                    return evts

                orig_run = ctx.run_full_flow_chat

                def _slow_run(*a: Any, **kw: Any) -> dict[str, Any]:
                    time.sleep(0.16)
                    return orig_run(*a, **kw)

                with patch.object(ctx, "run_full_flow_chat", side_effect=_slow_run):
                    req_slow = urllib.request.Request(
                        base + "/api/chat/stream",
                        data=json.dumps({
                            "question": "Jaka jest stolica Australii?",
                            "speaker": "przemek",
                            "zone": "biuro",
                            "voice_reply": True,
                            "enable_fillers": True,
                            "filler_delay_ms": 40,
                        }).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req_slow, timeout=10) as sr_slow:
                        evts_slow = _parse_sse(sr_slow.read().decode("utf-8"))
                names_slow = [e[0] for e in evts_slow]
                self.assertIn("filler", names_slow)
                self.assertLess(names_slow.index("filler"), names_slow.index("sentence"))
                filler_evt = next(p for n, p in evts_slow if n == "filler")
                self.assertTrue(filler_evt.get("is_filler"))
                self.assertIn(filler_evt.get("text"), ("Już sprawdzam.", "Chwileczkę.", "Moment."))
                self.assertTrue(base64.b64decode(filler_evt["wav_b64"]).startswith(b"RIFF"))
                done_slow = next(p for n, p in evts_slow if n == "done")
                self.assertTrue(done_slow["filler_played"])
                self.assertEqual(done_slow["filler_text"], filler_evt["text"])
                self.assertTrue(done_slow["debug_context"]["filler"]["played"])

                # Fast response cancels filler timer cleanly -> 0 filler events!
                req_fast = urllib.request.Request(
                    base + "/api/chat/stream",
                    data=json.dumps({
                        "question": "Jaka jest stolica Australii?",
                        "speaker": "przemek",
                        "zone": "biuro",
                        "voice_reply": True,
                        "enable_fillers": True,
                        "filler_delay_ms": 1500,
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req_fast, timeout=10) as sr_fast:
                    evts_fast = _parse_sse(sr_fast.read().decode("utf-8"))
                self.assertNotIn("filler", [e[0] for e in evts_fast])
                self.assertFalse(next(p for n, p in evts_fast if n == "done")["filler_played"])

                # Denied speaker (romek) NEVER gets a filler even with tiny delay!
                with patch.object(ctx, "run_full_flow_chat", side_effect=_slow_run):
                    req_denied = urllib.request.Request(
                        base + "/api/chat/stream",
                        data=json.dumps({
                            "question": "Włącz światło",
                            "speaker": "romek",
                            "zone": "salon",
                            "voice_reply": True,
                            "enable_fillers": True,
                            "filler_delay_ms": 10,
                        }).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req_denied, timeout=10) as sr_den:
                        evts_den = _parse_sse(sr_den.read().decode("utf-8"))
                self.assertNotIn("filler", [e[0] for e in evts_den])

                # reset_tts_cache() clears preloaded filler cache too
                ctx.reset_tts_cache()
                self.assertEqual(ctx._filler_cache, {})
                ctx.debug_mode = False

                # 10c. Continuous Home Listening Mode (/api/audio/chime + /api/audio/listen):
                #      16 kHz mono WAV fast-path (0 ffmpeg subprocesses!), wake+cmd, standalone wake_armed,
                #      armed follow-up, ambient ignored/recorded/private-dropped, voice stop, Resident-Only Wake!
                ch_ack = get_json("/api/audio/chime?kind=ack")
                self.assertTrue(base64.b64decode(ch_ack["wav_b64"]).startswith(b"RIFF"))
                self.assertEqual(ch_ack["kind"], "ack")

                import io
                import wave

                def _make_16k_wav_b64() -> str:
                    buf = io.BytesIO()
                    with wave.open(buf, "wb") as wf:
                        wf.setnchannels(1)
                        wf.setsampwidth(2)
                        wf.setframerate(16000)
                        wf.writeframes(b"\x02\x00" * 3200)  # 200 ms 16 kHz mono PCM16
                    return base64.b64encode(buf.getvalue()).decode("ascii")

                wav16_b64 = _make_16k_wav_b64()
                stt_reply = ["Hej Alfred, jaka jest pogoda?"]
                ctx._stt_backend = MockSTTBackend("mock-pl", fn=lambda _pcm: (stt_reply[0], 0.96))

                # 1) Wake word + command (uses zero-subprocess 16 kHz WAV fast-path!)
                r_wc = post_json("/api/audio/listen", {"audio_b64": wav16_b64, "speaker": "przemek", "zone": "biuro"})
                self.assertEqual(r_wc["action"], "command")
                self.assertEqual(r_wc["command"], "jaka jest pogoda?")
                self.assertEqual(r_wc["triggered_by"], "wake_word")
                self.assertTrue(r_wc["is_wake"])
                self.assertTrue(base64.b64decode(r_wc["ack_wav_b64"]).startswith(b"RIFF"))

                # 2) Standalone wake word ("Alfred?") -> wake_armed + ack chime
                stt_reply[0] = "Hej Alfred?"
                r_wa = post_json("/api/audio/listen", {"audio_b64": wav16_b64, "speaker": "przemek", "zone": "biuro"})
                self.assertEqual(r_wa["action"], "wake_armed")
                self.assertTrue(r_wa["wake_only"])
                self.assertTrue(base64.b64decode(r_wa["ack_wav_b64"]).startswith(b"RIFF"))

                # 3) Armed follow-up without repeating "Alfred"
                stt_reply[0] = "Jaka jest powierzchnia Polski?"
                r_arm = post_json("/api/audio/listen", {"audio_b64": wav16_b64, "speaker": "przemek", "zone": "biuro", "armed": True})
                self.assertEqual(r_arm["action"], "command")
                self.assertEqual(r_arm["command"], "Jaka jest powierzchnia Polski?")
                self.assertEqual(r_arm["triggered_by"], "armed_window")
                self.assertIsNone(r_arm["ack_wav_b64"])

                # 4) Ambient speech without wake word: ignored when save_to_memory=False
                stt_reply[0] = "Kupmy jutro mleko i masło."
                l1_before = len(fake_pg.saved_l1)
                r_amb0 = post_json("/api/audio/listen", {"audio_b64": wav16_b64, "speaker": "przemek", "zone": "biuro", "save_to_memory": False})
                self.assertEqual(r_amb0["action"], "ambient_ignored")
                self.assertFalse(r_amb0["saved_to_memory"])
                self.assertEqual(len(fake_pg.saved_l1), l1_before)

                # 5) Ambient speech with save_to_memory=True -> saved to L1 (mirroring home AudioGateway!)
                r_amb1 = post_json("/api/audio/listen", {"audio_b64": wav16_b64, "speaker": "przemek", "zone": "biuro", "save_to_memory": True})
                self.assertEqual(r_amb1["action"], "ambient_recorded")
                self.assertTrue(r_amb1["saved_to_memory"])
                self.assertEqual(len(fake_pg.saved_l1), l1_before + 1)

                # 6) Ambient speech in PRIVATE_MODE -> strictly dropped even when save_to_memory=True (DESIGN.md 1.2)
                r_ambp = post_json("/api/audio/listen", {"audio_b64": wav16_b64, "speaker": "przemek", "zone": "biuro", "save_to_memory": True, "private_mode": True})
                self.assertEqual(r_ambp["action"], "ambient_private_dropped")
                self.assertFalse(r_ambp["saved_to_memory"])
                self.assertEqual(len(fake_pg.saved_l1), l1_before + 1)

                # 7) Voice barge-in stop command ("Alfred, cisza!")
                stt_reply[0] = "Alfred, cisza!"
                r_stp = post_json("/api/audio/listen", {"audio_b64": wav16_b64, "speaker": "przemek", "zone": "biuro", "barge_in_only": True})
                self.assertEqual(r_stp["action"], "stop_speaking")
                self.assertTrue(r_stp["is_stop"])

                # 8) Resident-Only Wake: romek / guest ignored with ZERO chime & ZERO command
                stt_reply[0] = "Alfred, włącz światło w salonie."
                r_den = post_json("/api/audio/listen", {"audio_b64": wav16_b64, "speaker": "romek", "zone": "salon"})
                self.assertEqual(r_den["action"], "wake_denied")
                self.assertIsNone(r_den["ack_wav_b64"])

                # 10d. Voice Biometrics (/api/audio/biometrics/*) + Auto Speaker Attribution in /api/audio/stt & /api/audio/listen!
                vp_file = Path(td) / "voiceprints.json"

                def _make_voice_wav_b64(amp: int, duration_ms: int = 900) -> str:
                    buf = io.BytesIO()
                    n_s = int(16000 * duration_ms / 1000)
                    # Distinct DC-free square-ish amplitude signature so mock extractor distinguishes voices deterministically
                    samples = (amp if (i % 4 < 2) else -amp for i in range(n_s))
                    import struct
                    raw_pcm = struct.pack(f"<{n_s}h", *samples)
                    with wave.open(buf, "wb") as wf:
                        wf.setnchannels(1)
                        wf.setsampwidth(2)
                        wf.setframerate(16000)
                        wf.writeframes(raw_pcm)
                    return base64.b64encode(buf.getvalue()).decode("ascii")

                def _fake_voice_ext(pcm: bytes) -> list[float]:
                    import struct
                    if len(pcm) < 640:
                        return []
                    peak = max(abs(x) for x in struct.unpack("<64h", pcm[:128]))
                    if peak < 1500:
                        return [1.0, 0.0, 0.0, 0.0]  # przemek
                    if peak < 4500:
                        return [0.0, 1.0, 0.0, 0.0]  # marta
                    if peak < 8500:
                        return [0.0, 0.0, 1.0, 0.0]  # romek
                    return [0.0, 0.0, 0.0, 1.0]      # unknown stranger

                mock_sid = SpeakerIdentifier(
                    extractor=_fake_voice_ext,
                    threshold=0.60,
                    min_margin=0.06,
                    model_name="mock-campplus",
                    profiles_path=vp_file,
                )
                ctx._speaker_override = mock_sid
                ctx._speaker_id = mock_sid

                wav_przemek = _make_voice_wav_b64(1000)
                wav_marta = _make_voice_wav_b64(3000)
                wav_romek = _make_voice_wav_b64(7000)
                wav_stranger = _make_voice_wav_b64(12000)

                # Enroll przemek (2 samples), marta (1 sample), romek (1 sample)
                e_p1 = post_json("/api/audio/biometrics/enroll", {"person_id": "przemek", "audio_b64": wav_przemek})
                self.assertEqual(e_p1["samples_count"], 1)
                e_p2 = post_json("/api/audio/biometrics/enroll", {"person_id": "przemek", "audio_b64": wav_przemek})
                self.assertEqual(e_p2["samples_count"], 2)
                self.assertGreater(e_p2["consistency_with_previous"], 0.99)
                post_json("/api/audio/biometrics/enroll", {"person_id": "marta", "audio_b64": wav_marta})
                post_json("/api/audio/biometrics/enroll", {"person_id": "romek", "audio_b64": wav_romek})
                self.assertTrue(vp_file.is_file())

                # GET /api/audio/biometrics exposes metadata only (NEVER raw embedding vectors!)
                bio_st = get_json("/api/audio/biometrics")
                self.assertTrue(bio_st["available"])
                self.assertEqual(bio_st["enrolled_count"], 3)
                self.assertNotIn("[1.0", json.dumps(bio_st))

                # Verify live test endpoint
                ver_m = post_json("/api/audio/biometrics/verify", {"audio_b64": wav_marta})
                self.assertTrue(ver_m["confident"])
                self.assertEqual(ver_m["detected_speaker"], "marta")
                self.assertGreater(ver_m["score"], 0.95)

                # /api/audio/stt includes parallel biometrics attribution
                stt_reply[0] = "Jaka jest dzisiaj pogoda?"
                stt_p = post_json("/api/audio/stt", {"audio_b64": wav_przemek})
                self.assertEqual(stt_p["biometrics"]["detected_speaker"], "przemek")
                self.assertTrue(stt_p["biometrics"]["confident"])

                # /api/audio/listen with speaker="auto":
                #  - Przemek says "Alfred, jaka jest pogoda?" -> attributed to przemek + action=command
                stt_reply[0] = "Alfred, jaka jest pogoda?"
                a_p = post_json("/api/audio/listen", {"audio_b64": wav_przemek, "speaker": "auto", "zone": "biuro"})
                self.assertEqual(a_p["action"], "command")
                self.assertEqual(a_p["speaker"], "przemek")
                self.assertTrue(a_p["biometric_attributed"])

                #  - Marta speaks ambiently with save_to_memory=True -> saved to L1 under speaker="marta"!
                stt_reply[0] = "Kupmy jutro owoce dla Romka."
                a_m = post_json("/api/audio/listen", {"audio_b64": wav_marta, "speaker": "auto", "zone": "kuchnia", "save_to_memory": True})
                self.assertEqual(a_m["action"], "ambient_recorded")
                self.assertEqual(a_m["speaker"], "marta")
                self.assertEqual(fake_pg.saved_l1[-1]["speaker"], "marta")

                #  - Romek speaks wake word in Auto mode -> Resident-Only Wake DENIES cleanly!
                stt_reply[0] = "Alfred, włącz bajki."
                a_r = post_json("/api/audio/listen", {"audio_b64": wav_romek, "speaker": "auto", "zone": "salon"})
                self.assertEqual(a_r["action"], "wake_denied")
                self.assertEqual(a_r["speaker"], "romek")
                self.assertIsNone(a_r["ack_wav_b64"])

                #  - Unknown stranger voice in Auto mode -> auto-clustered as speaker_1 (Osoba#1) + wake_denied!
                a_u = post_json("/api/audio/listen", {"audio_b64": wav_stranger, "speaker": "auto", "zone": "salon"})
                self.assertEqual(a_u["action"], "wake_denied")
                self.assertEqual(a_u["speaker"], "speaker_1")
                self.assertEqual(a_u["speaker_name"], "Osoba#1")
                self.assertEqual(a_u["voice_access"], "none")
                self.assertTrue(a_u["biometrics"]["is_unknown_cluster"])

                # Config update + WAV sample download + single-sample delete & rebuild + full rebuild + delete voiceprint
                cfg_b = post_json("/api/audio/biometrics/config", {"threshold": 0.62, "min_margin": 0.07})
                self.assertAlmostEqual(cfg_b["biometrics"]["threshold"], 0.62)

                # Verify saved WAV samples metadata + HTTP WAV download with Content-Disposition attachment!
                p_samples = bio_st["profiles_by_id"]["przemek"]["samples"]
                self.assertEqual(len(p_samples), 2)
                s0_id = p_samples[0]["sample_id"]
                with urllib.request.urlopen(
                    f"{base}/api/audio/biometrics/sample?person_id=przemek&sample_id={s0_id}&download=1",
                    timeout=5,
                ) as dl_resp:
                    self.assertEqual(dl_resp.headers.get("Content-Type"), "audio/wav")
                    self.assertIn("attachment; filename=", dl_resp.headers.get("Content-Disposition") or "")
                    dl_bytes = dl_resp.read()
                    self.assertTrue(dl_bytes.startswith(b"RIFF") and b"WAVE" in dl_bytes[:16])

                # Delete 1 of Przemek's 2 WAV samples -> centroid recomputed cleanly with 1 remaining sample!
                del_s = post_json("/api/audio/biometrics/sample/delete", {"person_id": "przemek", "sample_id": s0_id})
                self.assertTrue(del_s["rebuilt"])
                self.assertEqual(del_s["biometrics"]["profiles_by_id"]["przemek"]["samples_count"], 1)
                self.assertEqual(len(del_s["biometrics"]["profiles_by_id"]["przemek"]["samples"]), 1)

                # Full rebuild from saved WAVs restores all centroids cleanly
                reb = post_json("/api/audio/biometrics/rebuild", {})
                self.assertEqual(reb["total_persons"], 3)
                self.assertEqual(reb["total_samples"], 3)

                del_b = post_json("/api/audio/biometrics/delete", {"person_id": "romek"})
                self.assertEqual(del_b["deleted"], 1)
                self.assertEqual(del_b["wav_samples_deleted"], 1)
                self.assertEqual(del_b["biometrics"]["enrolled_count"], 2)

                # 11. Interactive KG v2 (constant screen-space font + 4-level LOD), node-context, entity merge, Visibility Presets, Batch Cascading Reclassify, Backfill APIs
                with urllib.request.urlopen(base + "/static/kg_graph.js", timeout=5) as js_r:
                    js_body = js_r.read().decode("utf-8")
                    self.assertEqual(js_r.status, 200)
                    self.assertIn("KnowledgeGraphExplorer", js_body)
                    self.assertIn("getLodLevel", js_body)
                    self.assertIn("LabelPlacer", js_body)
                    self.assertNotIn("ctx.scale(", js_body)

                # KG Node Context (L3 cross-link) strictly respects vault boundary!
                nc_norm = get_json("/api/kg/node-context?name=Romek&include_vaults=1")
                self.assertTrue(nc_norm["vaults_excluded"])
                self.assertEqual(len(nc_norm["l3_facts"]), 1)
                ctx.debug_mode = True
                nc_dbg = get_json("/api/kg/node-context?name=Romek&include_vaults=1")
                self.assertFalse(nc_dbg["vaults_excluded"])
                self.assertEqual(len(nc_dbg["l3_facts"]), 2)
                ctx.debug_mode = False

                # KG Entity Merge blocks vault entity in normal mode, succeeds for household entities
                with self.assertRaises(urllib.error.HTTPError) as mg_err:
                    post_json("/api/kg/entity/merge", {"source_entity_id": 99, "target_entity_id": 1})
                self.assertEqual(mg_err.exception.code, 403)
                mg_ok = post_json("/api/kg/entity/merge", {"source_entity_id": 2, "target_entity_id": 1})
                self.assertEqual(mg_ok["merged_into_name"], "Romek")
                self.assertEqual(mg_ok["relations_updated"], 2)

                vpres = get_json("/api/memory/visibility-presets")
                self.assertGreaterEqual(len(vpres["presets"]), 9)
                self.assertIn("PUBLIC", vpres["flags"])

                rc_prev = post_json("/api/memory/reclassify", {"layer": "l3", "id": 1, "preset": "relatives", "cascade": True, "dry_run": True})
                self.assertTrue(rc_prev["dry_run"])
                self.assertEqual(rc_prev["target"]["scope"], "HOUSEHOLD")
                self.assertIn("RELATIVES", rc_prev["target"]["flags"])
                self.assertEqual(rc_prev["counts"]["l2"], 1)
                self.assertEqual(rc_prev["counts"]["l1"], 2)

                # Batch reclassify supports multiple item_ids in one request
                rc_batch = post_json("/api/memory/reclassify", {"layer": "l3", "item_ids": [1, 3], "preset": "public", "cascade": True, "dry_run": True})
                self.assertEqual(rc_batch["batch_count"], 2)
                self.assertEqual(rc_batch["counts"]["l3"], 2)
                self.assertEqual(rc_batch["counts"]["l2"], 2)

                # Reclassifying an existing vault item (#2) is blocked (403) in normal mode, allowed in debug mode!
                ctx.debug_mode = False
                with self.assertRaises(urllib.error.HTTPError) as rc_err:
                    post_json("/api/memory/reclassify", {"layer": "l3", "id": 2, "preset": "family", "dry_run": False})
                self.assertEqual(rc_err.exception.code, 403)
                ctx.debug_mode = True
                rc_ok = post_json("/api/memory/reclassify", {"layer": "l3", "id": 2, "preset": "family", "dry_run": False})
                self.assertEqual(rc_ok["target"]["scope"], "HOUSEHOLD")
                ctx.debug_mode = False

                # Configurable backfill window + Signal QR hint + Backfill status + Force Backfill
                bf_cfg = post_json("/api/bridges/backfill-config", {"days": 180, "bridge": "all"})
                self.assertEqual(bf_cfg["days"], 180)
                self.assertEqual(get_json("/api/bridges/backfill/status")["default_backfill_days"], 180)
                sig_qr = get_json("/api/bridges/signal/qr?backfill_days=45")
                self.assertTrue(sig_qr["qr_data_url"].startswith("data:image/png;base64,"))
                self.assertEqual(sig_qr["backfill_days"], 45)
                self.assertIn("history_transfer_hint", sig_qr)

                with patch.object(
                    ctx,
                    "trigger_bridges_backfill",
                    return_value={
                        "total_rooms": 4,
                        "total_archived_new": 12,
                        "total_duplicates_skipped": 88,
                        "lookback_days": 180,
                        "force": True,
                        "account": "whatsapp:przemek",
                        "zero_duplicates_guaranteed": True,
                    },
                ) as mock_bf:
                    bf_sync = post_json(
                        "/api/bridges/backfill",
                        {"lookback_days": 180, "force": True, "platforms": ["whatsapp"], "account": "whatsapp:przemek", "async": False},
                    )
                    self.assertEqual(bf_sync["total_archived_new"], 12)
                    self.assertEqual(bf_sync["total_duplicates_skipped"], 88)
                    self.assertEqual(bf_sync["account"], "whatsapp:przemek")
                    self.assertTrue(bf_sync["zero_duplicates_guaranteed"])
                    self.assertEqual(mock_bf.call_args.kwargs.get("account"), "whatsapp:przemek")
            finally:
                srv.shutdown()
                srv.server_close()

    def test_bridge_pairing_qr_unpacks_m_new_content_and_isolates_attempts(self) -> None:
        ctrl = BridgePairingController(
            synapse_url="http://synapse.local:8008",
            accounts_provider=lambda: "przemek:tok_przemek",
            signal_api_url="http://signal.local:8080",
        )
        # Matrix returns dir=b (newest first). Simulate:
        #   1) old timed out attempt
        #   2) fresh `!wa login qr`
        #   3) initial QR image $e1 (mxc://old_qr)
        #   4) m.replace edit $e2 with refreshed QR inside m.new_content (mxc://fresh_qr)
        chunk_active_qr = [
            {
                "event_id": "$e2",
                "type": "m.room.message",
                "sender": "@whatsappbot:alfred.local",
                "origin_server_ts": 1004,
                "content": {
                    "msgtype": "m.image",
                    "body": "* qr.png",
                    "url": "mxc://alfred.local/outer_stale",
                    "m.new_content": {
                        "msgtype": "m.image",
                        "body": "qr.png",
                        "url": "mxc://alfred.local/fresh_qr_v2",
                    },
                    "m.relates_to": {"rel_type": "m.replace", "event_id": "$e1"},
                },
            },
            {
                "event_id": "$e1",
                "type": "m.room.message",
                "sender": "@whatsappbot:alfred.local",
                "origin_server_ts": 1003,
                "content": {
                    "msgtype": "m.image",
                    "body": "qr.png",
                    "url": "mxc://alfred.local/first_qr_v1",
                },
            },
            {
                "event_id": "$e0",
                "type": "m.room.message",
                "sender": "@przemek:alfred.local",
                "origin_server_ts": 1002,
                "content": {"msgtype": "m.text", "body": "!wa login qr"},
            },
            {
                "event_id": "$e_old_timeout",
                "type": "m.room.message",
                "sender": "@whatsappbot:alfred.local",
                "origin_server_ts": 900,
                "content": {"msgtype": "m.notice", "body": "Login timed out"},
            },
        ]
        downloaded: list[str] = []

        def _fake_synapse(path: str, **_kw: Any) -> dict[str, Any]:
            if path == "/_matrix/client/v3/joined_rooms":
                return {"joined_rooms": ["!mgmt:alfred.local"]}
            if path.endswith("/joined_members"):
                return {"joined": {"@przemek:alfred.local": {}, "@whatsappbot:alfred.local": {}}}
            if "/messages?" in path:
                return {"chunk": current_chunk}
            return {}

        def _fake_download(mxc: str, **_kw: Any) -> str:
            downloaded.append(mxc)
            return f"data:image/png;base64,MOCK_{mxc.rsplit('/', 1)[-1]}"

        current_chunk = chunk_active_qr
        with (
            patch.object(ctrl, "_synapse_json", side_effect=_fake_synapse),
            patch.object(ctrl, "_download_mxc_data_url", side_effect=_fake_download),
        ):
            res_qr = ctrl.poll_management_room(bridge="whatsapp", user="przemek")
            self.assertEqual(res_qr["state"], "qr")
            self.assertEqual(res_qr["qr_data_url"], "data:image/png;base64,MOCK_fresh_qr_v2")
            # Must download ONLY the single latest refreshed QR (never v1 or outer_stale!)
            self.assertEqual(downloaded, ["mxc://alfred.local/fresh_qr_v2"])

            # Subsequent m.replace edit completing login MUST clear QR and set state=logged_in
            current_chunk = [
                {
                    "event_id": "$e3",
                    "type": "m.room.message",
                    "sender": "@whatsappbot:alfred.local",
                    "origin_server_ts": 1005,
                    "content": {
                        "msgtype": "m.notice",
                        "body": "* Successfully logged in as Przemek (+48600)",
                        "url": "mxc://alfred.local/should_not_inherit",
                        "m.new_content": {
                            "msgtype": "m.notice",
                            "body": "Successfully logged in as Przemek (+48600)",
                        },
                        "m.relates_to": {"rel_type": "m.replace", "event_id": "$e1"},
                    },
                },
                *chunk_active_qr,
            ]
            res_ok = ctrl.poll_management_room(bridge="whatsapp", user="przemek")
            self.assertEqual(res_ok["state"], "logged_in")
            self.assertIsNone(res_ok["qr_data_url"])

            # Timeout edit after login_qr MUST set state=timed_out and clear QR
            current_chunk = [
                {
                    "event_id": "$e4",
                    "type": "m.room.message",
                    "sender": "@whatsappbot:alfred.local",
                    "origin_server_ts": 1006,
                    "content": {
                        "msgtype": "m.notice",
                        "body": "* Login timed out",
                        "m.new_content": {"msgtype": "m.notice", "body": "Login timed out"},
                    },
                },
                *chunk_active_qr,
            ]
            res_to = ctrl.poll_management_room(bridge="whatsapp", user="przemek")
            self.assertEqual(res_to["state"], "timed_out")
            self.assertIsNone(res_to["qr_data_url"])

            # matrix_action(login_qr) must wait across empty initial polls until QR arrives
            poll_seq = iter([
                {"room_id": "!mgmt:alfred.local", "bot": "@whatsappbot:alfred.local", "messages": [], "qr_data_url": None, "state": "idle"},
                {"room_id": "!mgmt:alfred.local", "bot": "@whatsappbot:alfred.local", "messages": [], "qr_data_url": "data:image/png;base64,READY", "state": "qr"},
            ])
            with (
                patch.object(ctrl, "_get_or_create_mgmt_room", return_value="!mgmt:alfred.local"),
                patch.object(ctrl, "_send_text") as mock_send,
                patch.object(ctrl, "poll_management_room", side_effect=lambda **_k: next(poll_seq)),
                patch("orchestrator.admin_server.time.sleep", return_value=None),
            ):
                act_res = ctrl.matrix_action(bridge="whatsapp", user="przemek", action="login_qr")
                self.assertEqual(act_res["state"], "qr")
                self.assertEqual(act_res["qr_data_url"], "data:image/png;base64,READY")
                sent_cmds = [c.args[2] for c in mock_send.call_args_list]
                self.assertEqual(sent_cmds, ["!wa cancel", "!wa login qr"])

    def test_factory_reset_wipe_all_databases_api_guards_and_orchestration(self) -> None:
        """Full HTTP API test for Factory Reset across ALL DBs (alfred, synapse, mautrix_*, Redis, Signal) + whitelists."""
        # 1. Security whitelist checks
        dk_guard = DockerUnixClient("/nonexistent/docker.sock")
        with self.assertRaises(PermissionError):
            dk_guard.stop_service("postgres")
        with self.assertRaises(PermissionError):
            dk_guard.start_service("bocian")
        with self.assertRaises(PermissionError):
            dk_guard.exec_in_service("gemma", ["ls"])
        pg_guard = PostgresStore.__new__(PostgresStore)
        with self.assertRaises(PermissionError):
            pg_guard.admin_reset_sibling_database("postgres")
        with self.assertRaises(PermissionError):
            pg_guard.admin_reset_sibling_database("alfred")

        with tempfile.TemporaryDirectory() as td:
            env_path = Path(td) / ".env"
            vp_test_path = Path(td) / "voiceprints" / "profiles.json"
            env_path.write_text(
                f"GEMINI_API_KEY=keep_me_secret\nMATRIX_SYNC_ACCOUNTS=przemek:old_p,marta:old_m\nALFRED_VOICEPRINTS_FILE={vp_test_path}\n",
                encoding="utf-8",
            )
            env_mgr_guard = EnvConfigManager(env_path)
            with self.assertRaises(PermissionError):
                env_mgr_guard.set_internal_key("GEMINI_API_KEY", "hacked")

            events: list[str] = []

            class _FakeNukePG(_FakePG):
                def admin_all_databases_overview(self, *, include_vaults: bool = False) -> dict[str, Any]:
                    return {
                        "alfred": {"available": True, "size_bytes": 102400, "counts": {"memory_l1": 3}, "total_rows": 3, "persons_total": 4, "persons_custom": 1, "vaults_visible": include_vaults},
                        "synapse": {"available": True, "size_bytes": 204800, "tables": 177, "counts": {"rooms": 5, "events": 50, "media": 4, "users": 9}},
                        "mautrix_whatsapp": {"available": True, "size_bytes": 65536, "tables": 42, "counts": {"portals": 4, "messages": 40, "ghosts": 8, "logins": 1}},
                        "mautrix_meta": {"available": True, "size_bytes": 32768, "tables": 51, "counts": {"portals": 0, "messages": 0, "ghosts": 0, "logins": 0}},
                    }

                def admin_wipe_alfred_database_complete(self, *, reset_persons: bool = False) -> dict[str, Any]:
                    events.append(f"wipe_alfred:reset_persons={reset_persons}")
                    return {"database": "alfred", "tables_truncated": ["memory_l1"], "tables_count": 18, "vaults_wiped": True, "persons_reset_to_defaults": reset_persons}

                def admin_reset_sibling_database(self, dbname: str) -> dict[str, Any]:
                    events.append(f"wipe_sibling:{dbname}")
                    return {"database": dbname, "wiped": True, "tables_dropped": 42, "backends_terminated": 1}

            class _FakeRedisFull(_FakeRedis):
                def dbsize(self) -> int:
                    return 7

                def flushall(self) -> None:
                    events.append("redis:flushall")
                    self.flushdb()

            class _FakeDockerFull:
                def available(self) -> bool:
                    return True

                def list_alfred_containers(self) -> list[dict[str, Any]]:
                    return []

                def stop_service(self, svc: str, *, timeout: int = 10) -> dict[str, Any]:
                    events.append(f"stop:{svc}")
                    return {"service": svc, "stopped": True}

                def start_service(self, svc: str) -> dict[str, Any]:
                    events.append(f"start:{svc}")
                    return {"service": svc, "started": True}

                def wait_service_healthy(self, svc: str, *, timeout_s: float = 45.0) -> bool:
                    events.append(f"wait_healthy:{svc}")
                    return True

                def exec_in_service(self, svc: str, cmd: list[str], *, timeout: float = 30.0) -> tuple[int, str]:
                    events.append(f"exec:{svc}:{cmd[0]}")
                    if cmd[0] == "python3":
                        return 0, json.dumps({"przemek": "new_tok_p_999", "marta": "new_tok_m_999"})
                    return 0, ""

            class _FakeBridgesFull:
                synapse_url = "http://synapse.local:8008"

                def signal_status(self) -> dict[str, Any]:
                    return {"ok": True, "accounts": ["+48665763670"]}

                def purge_chat_logins(self, **kwargs: Any) -> dict[str, Any]:
                    events.append(f"signal_purge:{','.join(kwargs.get('platforms', []))}")
                    return {"platforms": ["signal"], "results": {"signal": {"status": "cleared"}}}

            pg = _FakeNukePG()
            r_main = _FakeRedisFull()
            r_l1 = _FakeRedisFull()
            iso_sid = SpeakerIdentifier(
                extractor=lambda _p: [1.0, 0.0, 0.0],
                model_name="mock-isolated",
                profiles_path=vp_test_path,
            )
            iso_sid.enroll("przemek", b"\x10\x05" * 16000)
            iso_sid.save_profiles()
            ctx = AlfredAdminContext(
                pg=pg,
                env_path=env_path,
                docker=_FakeDockerFull(),  # type: ignore[arg-type]
                gemini=_FakeGemini(),  # type: ignore[arg-type]
                bridges=_FakeBridgesFull(),  # type: ignore[arg-type]
                speaker_identifier=iso_sid,
                enable_embedder=False,
                debug_mode=False,
            )
            # Strict isolation guard: factory reset test MUST NEVER touch live /data/voiceprints!
            self.assertTrue(str(ctx._voiceprint_samples_root()).startswith(str(Path(td))))
            ctx.privacy_store._r = r_main
            ctx.redis_l1._r = r_l1

            srv = create_server(ctx, host="127.0.0.1", port=0)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                def post_json(path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{port}{path}",
                        data=json.dumps(payload).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    try:
                        with urllib.request.urlopen(req, timeout=5) as resp:
                            return resp.status, json.loads(resp.read().decode("utf-8"))
                    except urllib.error.HTTPError as exc:
                        return exc.code, json.loads(exc.read().decode("utf-8"))

                # 2. Preview returns all 4 PG DBs + 2 Redises + Signal without mutating anything
                st_prev, prev = post_json("/api/system/wipe-all-databases/preview", {})
                self.assertEqual(st_prev, 200)
                self.assertTrue(prev["dry_run"])
                self.assertEqual(prev["postgres"]["synapse"]["tables"], 177)
                self.assertEqual(prev["redis"]["total_keys"], 14)
                self.assertEqual(prev["signal"]["accounts_count"], 1)
                self.assertEqual(events, [])

                # 3. Wrong confirmation phrase MUST be rejected with HTTP 400
                st_bad, _ = post_json("/api/system/wipe-all-databases", {"confirm": True, "confirm_phrase": "USUN"})
                self.assertEqual(st_bad, 400)
                self.assertEqual(events, [])

                # 4. Exact phrase "USUN WSZYSTKO" runs full clean Factory Reset & Synapse auto-reprovision!
                st_ok, res = post_json(
                    "/api/system/wipe-all-databases",
                    {
                        "confirm": True,
                        "confirm_phrase": "USUN WSZYSTKO",
                        "wipe_alfred_db": True,
                        "reset_persons": True,
                        "wipe_bridges_db": True,
                        "wipe_redis": True,
                        "wipe_signal": True,
                    },
                )
                self.assertEqual(st_ok, 200)
                self.assertTrue(res["ok"])
                self.assertTrue(res["alfred_db"]["persons_reset_to_defaults"])
                self.assertTrue(res["synapse_reprovision"]["reprovisioned"])
                self.assertEqual(res["sibling_dbs"]["synapse"]["wiped"], True)
                self.assertTrue(res["redis"]["main_flushed"])
                self.assertTrue(res["redis"]["l1_flushed"])

                # Exact lifecycle ordering: stop writers -> wipe -> start synapse + reprovision -> start bridges + core
                self.assertLess(events.index("stop:matrix-synapse"), events.index("wipe_sibling:synapse"))
                self.assertLess(events.index("wipe_sibling:synapse"), events.index("start:matrix-synapse"))
                self.assertLess(events.index("wait_healthy:matrix-synapse"), events.index("exec:matrix-synapse:python3"))
                self.assertLess(events.index("exec:matrix-synapse:python3"), events.index("start:orchestrator"))
                self.assertEqual(events.count("redis:flushall"), 2)
                self.assertIn("signal_purge:signal", events)
                self.assertIn("wipe_alfred:reset_persons=True", events)

                # .env preserves GEMINI_API_KEY and received fresh MATRIX_SYNC_ACCOUNTS!
                env_txt = env_path.read_text(encoding="utf-8")
                self.assertIn("GEMINI_API_KEY=keep_me_secret", env_txt)
                self.assertIn("MATRIX_SYNC_ACCOUNTS=przemek:new_tok_p_999,marta:new_tok_m_999", env_txt)
            finally:
                srv.shutdown()
                srv.server_close()

    def test_chat_export_regression_routing_agenda_and_no_spurious_archive_downgrade(self) -> None:
        """Regression test for real exported chat issues:
        1. 'Ile ludzi mieszka w Polsce?' -> GEMINI_GENERAL (no fail-safe local!).
        2. 'Jaka jest powierzchnia Polski?' -> GEMINI_GENERAL (NEVER queries messages_archive!).
        3. 'Co na dzisiaj?' -> daily agenda path drops months-old L3 prefs and injects live reminders/empty notice.
        4. 'Gdzie warto pojechać na ferie zimowe z Romkiem?' -> GEMINI_WITH_CONTEXT with public household roster,
           ZERO spurious messages_archive downgrade!
        """
        with tempfile.TemporaryDirectory() as td:
            env_p = Path(td) / ".env"
            env_p.write_text(
                f"GEMINI_API_KEY=test_key_1234567890\nALFRED_VOICEPRINTS_FILE={Path(td) / 'voiceprints' / 'profiles.json'}\n",
                encoding="utf-8",
            )

            class _AdversarialPG(_FakePG):
                def __init__(self) -> None:
                    super().__init__()
                    self.archive_calls: list[str] = []
                    self.reminder_calls: int = 0
                    self.upcoming_reminders: list[dict[str, Any]] = []

                def search_messages_archive(self, q: str, **_kw: Any) -> list[dict[str, Any]]:
                    self.archive_calls.append(q)
                    # Adversarial noisy hit that would hijack Gemini if called on general/advice queries!
                    return [{
                        "msg_id": 922,
                        "platform": "whatsapp",
                        "chat_name": "Maple Bear - PreK",
                        "sender_name": "Marta",
                        "scope": "HOUSEHOLD",
                        "sent_at": "2026-11-22T18:38:55+00:00",
                        "content": "Bardzo długa notatka o przedszkolu po polsku " * 50,
                    }]

                def search_memory_l3(self, q: str, **_kw: Any) -> list[L3Fact]:
                    if "dzisiaj" in q.lower():
                        return [
                            L3Fact(
                                18, "PRIVATE:przemek",
                                "Przemek ma zadania: podpisanie uchwały o wodomierzach.",
                                "przemek", category="preferences", source_date="2026-07-20",
                            ),
                            L3Fact(
                                19, "PRIVATE:przemek",
                                "Zuzanna nadawała przesyłkę do paczkomatu w Owczarach.",
                                "przemek", category="preferences", source_date="2026-08-18",
                            ),
                        ]
                    return []

                def fetch_upcoming_reminders(self, **_kw: Any) -> list[dict[str, Any]]:
                    self.reminder_calls += 1
                    return list(self.upcoming_reminders)

            fake_pg = _AdversarialPG()
            fake_gem = _FakeGemini()
            fake_r = _FakeRedis()
            ctx = AlfredAdminContext(
                pg=fake_pg,  # type: ignore[arg-type]
                env_path=env_p,
                docker=DockerUnixClient("/nonexistent/docker.sock"),
                gemini=fake_gem,  # type: ignore[arg-type]
                bridges=_FakeBridges(),  # type: ignore[arg-type]
                tts_backend=MockTTSBackend(),
                stt_backend=MockSTTBackend(model_name="mock-parakeet"),
                speaker_identifier=SpeakerIdentifier(
                    extractor=lambda _p: [1.0, 0.0],
                    model_name="mock-isolated",
                    profiles_path=Path(td) / "voiceprints" / "profiles.json",
                ),
                enable_embedder=False,
                debug_mode=True,
            )
            ctx.privacy_store._r = fake_r
            ctx.redis_l1._r = fake_r
            ctx.l1_stream._r = fake_r

            # 1. Geography/demographics: GEMINI_GENERAL, ZERO archive queries!
            r1 = ctx.run_full_flow_chat(question="Ile ludzi mieszka w Polsce?", speaker="przemek", zone="biuro", house_mode="SOLO_PRZEMEK")
            self.assertEqual(r1["route"], "GEMINI_GENERAL")
            self.assertEqual(r1["backend"], "gemini")
            self.assertEqual(r1["messages_used"], 0)
            self.assertFalse(r1["sensitive_context_downgrade"])

            # 2. Area of Poland: GEMINI_GENERAL, ZERO archive queries!
            r2 = ctx.run_full_flow_chat(question="Jaka jest powierzchnia Polski?", speaker="przemek", zone="biuro", house_mode="SOLO_PRZEMEK")
            self.assertEqual(r2["route"], "GEMINI_GENERAL")
            self.assertEqual(r2["backend"], "gemini")
            self.assertEqual(r2["messages_used"], 0)
            self.assertEqual(r2["debug_context"]["router"]["downgrade_reasons"], [])

            # 3. 'Gdzie warto pojechać na ferie zimowe z Romkiem?' -> GEMINI_WITH_CONTEXT + public roster, ZERO archive queries!
            r3 = ctx.run_full_flow_chat(question="Gdzie warto pojechać na ferie zimowe z Romkiem?", speaker="przemek", zone="biuro", house_mode="SOLO_PRZEMEK")
            self.assertEqual(r3["route"], "GEMINI_WITH_CONTEXT")
            self.assertEqual(r3["backend"], "gemini")
            self.assertEqual(r3["messages_used"], 0)
            self.assertIn("Romek (syn, rodzaj męski)", r3["debug_context"]["context_injected"]["household_roster"])

            # 4. 'Co na dzisiaj?' -> daily agenda path drops 5-month-old L3 prefs and queries reminders!
            r4 = ctx.run_full_flow_chat(question="Co na dzisiaj?", speaker="przemek", zone="biuro", house_mode="SOLO_PRZEMEK")
            self.assertTrue(r4["daily_agenda_query"])
            self.assertEqual(r4["l3_used"], 0)  # Stale July/August prefs filtered out!
            self.assertGreaterEqual(fake_pg.reminder_calls, 1)
            self.assertIn("brak zaplanowanych wydarzeń ani pilnych zadań", r4["debug_context"]["context_injected"]["prompt_facts_preview"])

            # None of those 4 turns should EVER have touched messages_archive!
            self.assertEqual(fake_pg.archive_calls, [])

            # 5. Explicit WhatsApp question STILL queries messages_archive & downgrades to local Bocian (zero leak!)
            gem_before = len(fake_gem.received_prompts)
            with patch("orchestrator.turn_handler.stream_openai_sse", return_value=iter(["Marta pisała o zebraniu."])):
                r5 = ctx.run_full_flow_chat(question="Co pisała Marta na WhatsAppie o przedszkolu?", speaker="przemek", zone="biuro", house_mode="SOLO_PRZEMEK")
            self.assertEqual(r5["route"], "LOCAL_PRIVATE")
            self.assertEqual(r5["backend"], "bocian")
            self.assertEqual(r5["messages_used"], 1)
            self.assertEqual(len(fake_gem.received_prompts), gem_before)  # ZERO cloud egress!
            self.assertEqual(len(fake_pg.archive_calls), 1)

    def test_continuous_listening_coalesces_single_speaker_under_4s_and_splits_on_gap_speaker_wake(self) -> None:
        """Admin continuous listening must match home 4s L1 coalescing, updating ONE L1 row & Redis L1 entry in place."""
        import struct
        import wave
        import io as _io

        def _wav_1s() -> bytes:
            buf = _io.BytesIO()
            with wave.open(buf, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(struct.pack("<" + "h" * 16000, *([1200] * 16000)))
            return buf.getvalue()

        wav_bytes = _wav_1s()
        stt_lines = iter(
            [
                ("Kupimy dziś wieczorem pizzę", 0.91),
                ("albo zrobimy makaron z pesto.", 0.92),
                ("Jutro rano trzeba zatankować.", 0.90),
                ("Dobrze, pamiętam o paliwie.", 0.93),
                ("Alfred, wyłącz światło.", 0.95),
                ("Zaraz idę spać.", 0.90),
                ("Włącz lampkę w biurze.", 0.91),
                ("Ale dziś pada deszcz.", 0.89),
            ]
        )

        with tempfile.TemporaryDirectory() as td:
            env_p = Path(td) / ".env"
            env_p.write_text(
                f"GEMINI_API_KEY=test_key_1234567890\nALFRED_VOICEPRINTS_FILE={Path(td) / 'voiceprints' / 'profiles.json'}\n",
                encoding="utf-8",
            )
            fake_pg = _FakePG()
            fake_r = _FakeRedis()
            ctx = AlfredAdminContext(
                pg=fake_pg,  # type: ignore[arg-type]
                env_path=env_p,
                docker=DockerUnixClient("/nonexistent/docker.sock"),
                gemini=_FakeGemini(),  # type: ignore[arg-type]
                bridges=_FakeBridges(),  # type: ignore[arg-type]
                tts_backend=MockTTSBackend(),
                stt_backend=MockSTTBackend("mock-parakeet", lambda _p: next(stt_lines)),
                speaker_identifier=SpeakerIdentifier(
                    extractor=lambda _p: [1.0, 0.0],
                    model_name="mock-isolated",
                    profiles_path=Path(td) / "voiceprints" / "profiles.json",
                ),
                enable_embedder=False,
                debug_mode=True,
            )
            ctx.privacy_store._r = fake_r
            ctx.redis_l1._r = fake_r
            ctx.l1_stream._r = fake_r

            # 1. Chunk 1 by Przemek [100_000..101_000]
            c1 = ctx.process_continuous_audio_bytes(
                wav_bytes, speaker="przemek", zone="biuro", save_to_memory=True, start_ts_ms=100_000, end_ts_ms=101_000
            )
            self.assertFalse(c1["merged"])
            self.assertEqual(c1["action"], "ambient_recorded")
            self.assertEqual(len(fake_pg.saved_l1), 1)
            uid1 = c1["utterance_id"]

            # 2. Chunk 2 by Przemek after 2.0 s gap (< 4 s) -> MERGED in place into SAME L1 row!
            c2 = ctx.process_continuous_audio_bytes(
                wav_bytes, speaker="przemek", zone="biuro", save_to_memory=True, start_ts_ms=103_000, end_ts_ms=104_000
            )
            self.assertTrue(c2["merged"])
            self.assertEqual(c2["utterance_id"], uid1)
            self.assertEqual(c2["chunks_count"], 2)
            self.assertEqual(c2["text"], "Kupimy dziś wieczorem pizzę albo zrobimy makaron z pesto.")
            self.assertEqual(len(fake_pg.saved_l1), 1)
            self.assertEqual(fake_pg.saved_l1[0]["text"], "Kupimy dziś wieczorem pizzę albo zrobimy makaron z pesto.")
            # L1 stream must have emitted utterance_draft followed by utterance_append with the SAME utterance_id
            uid1_events = [f for _sk, f in fake_r.stream_entries if f.get("utterance_id") == uid1]
            self.assertEqual([e.get("event") for e in uid1_events], ["utterance_draft", "utterance_append"])
            self.assertEqual(uid1_events[-1]["text"], "Kupimy dziś wieczorem pizzę albo zrobimy makaron z pesto.")
            # Also verify RedisL1Buffer replaces matching uid in place (0 duplicates in Redis L1 RAM)
            ctx.redis_l1.append_utterance("biuro", "przemek", "Kupimy dziś wieczorem pizzę", external_utterance_id=uid1)
            ctx.redis_l1.append_utterance("biuro", "przemek", "Kupimy dziś wieczorem pizzę albo zrobimy makaron z pesto.", external_utterance_id=uid1)
            l1_uid1 = [json.loads(v) for _sc, v in fake_r.zsets.get("l1:biuro", []) if json.loads(v).get("uid") == uid1]
            self.assertEqual(len(l1_uid1), 1)
            self.assertEqual(l1_uid1[0]["text"], "Kupimy dziś wieczorem pizzę albo zrobimy makaron z pesto.")

            # 3. Chunk 3 by Przemek after 4.5 s gap (>= 4 s) -> NEW L1 row!
            c3 = ctx.process_continuous_audio_bytes(
                wav_bytes, speaker="przemek", zone="biuro", save_to_memory=True, start_ts_ms=108_500, end_ts_ms=109_500
            )
            self.assertFalse(c3["merged"])
            self.assertNotEqual(c3["utterance_id"], uid1)
            self.assertEqual(c3["merge_reset_reason"], "gap_timeout")
            self.assertEqual(len(fake_pg.saved_l1), 2)

            # 4. Chunk 4 by Marta after 1.0 s gap -> speaker changed -> NEW L1 row!
            c4 = ctx.process_continuous_audio_bytes(
                wav_bytes, speaker="marta", zone="biuro", save_to_memory=True, start_ts_ms=110_500, end_ts_ms=111_500
            )
            self.assertFalse(c4["merged"])
            self.assertEqual(c4["merge_reset_reason"], "speaker_changed")
            self.assertEqual(len(fake_pg.saved_l1), 3)

            # 5. Chunk 5 by Marta after 0.5 s says wake word -> NEW command, not merged!
            c5 = ctx.process_continuous_audio_bytes(
                wav_bytes, speaker="marta", zone="biuro", save_to_memory=True, start_ts_ms=112_000, end_ts_ms=113_000
            )
            self.assertFalse(c5["merged"])
            self.assertEqual(c5["action"], "command")
            self.assertEqual(c5["command"], "wyłącz światło.")
            self.assertEqual(c5["merge_reset_reason"], "wake_word")

            # 6. Chunk 6 by Marta 1.0 s after wake command -> NEW ambient L1 row (never merges into wake!)
            c6 = ctx.process_continuous_audio_bytes(
                wav_bytes, speaker="marta", zone="biuro", save_to_memory=True, start_ts_ms=114_000, end_ts_ms=115_000
            )
            self.assertFalse(c6["merged"])
            self.assertEqual(c6["action"], "ambient_recorded")
            self.assertEqual(len(fake_pg.saved_l1), 4)

            # 7. Armed follow-up command (armed=True) + ambient speech 1.0 s later -> NEITHER merges!
            c7 = ctx.process_continuous_audio_bytes(
                wav_bytes, speaker="marta", zone="biuro", save_to_memory=True, armed=True, start_ts_ms=116_000, end_ts_ms=117_000
            )
            self.assertFalse(c7["merged"])
            self.assertEqual(c7["action"], "command")
            c8 = ctx.process_continuous_audio_bytes(
                wav_bytes, speaker="marta", zone="biuro", save_to_memory=True, armed=False, start_ts_ms=118_000, end_ts_ms=119_000
            )
            self.assertFalse(c8["merged"])
            self.assertEqual(c8["action"], "ambient_recorded")
            self.assertEqual(c8["text"], "Ale dziś pada deszcz.")
            self.assertEqual(len(fake_pg.saved_l1), 5)


@unittest.skipUnless(LIVE, "Set ALFRED_LIVE_TESTS=1 for live PostgreSQL vault-isolation & purge E2E")
class TestAdminConsoleLivePostgres(unittest.TestCase):
    def test_live_vault_isolation_and_date_range_purge(self) -> None:
        pg = PostgresStore()
        tag = "ADMIN_PURGE_TEST_TOKEN_987123"
        vault_tag = "ADMIN_VAULT_SECRET_NEVER_VISIBLE_987123"
        t_start = dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=2)

        l1_id = pg.save_l1_utterance(zone="biuro", speaker="przemek", text=f"Test rozmowy {tag}")
        pub_l3_id = pg.save_l3_fact_candidate(
            scope="HOUSEHOLD",
            owner_id="przemek",
            category="home",
            content=f"Jawny fakt testowy {tag}",
            source="[Przemek] test",
            confirmed=True,
        )
        vault_l3_id = pg.save_l3_fact_candidate(
            scope="PRIVATE:przemek",
            owner_id="przemek",
            category="gift",
            content=f"Sejf Przemka {vault_tag}",
            source="[Przemek] tajny prezent",
            flags=["SECRET"],
            confirmed=True,
        )
        t_end = dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=2)

        try:
            # 1. Normal browse (include_vaults=False) MUST see HOUSEHOLD L3, NEVER PRIVATE:przemek vault!
            l3_rows = pg.admin_browse_memory("l3", limit=50, query="987123", include_vaults=False)
            contents = [r["content"] for r in l3_rows]
            self.assertTrue(any(tag in c for c in contents))
            self.assertFalse(any(vault_tag in c for c in contents))

            # 1b. Debug browse (include_vaults=True) unlocks personal vaults & VAULTS scope filter!
            l3_dbg_vaults = pg.admin_browse_memory("l3", limit=50, query="987123", include_vaults=True, scope_filter="VAULTS")
            self.assertTrue(any(vault_tag in r["content"] for r in l3_dbg_vaults))
            self.assertFalse(any(tag in r["content"] for r in l3_dbg_vaults))

            # 2. Date-range purge MUST delete L1 + public L3, leaving PRIVATE:przemek vault 100% intact!
            prev = pg.admin_purge_time_range(start_ts=t_start, end_ts=t_end, layers=["l1", "l3"], zone="biuro", dry_run=True)
            self.assertGreaterEqual(prev["l1"], 1)
            self.assertGreaterEqual(prev["l3"], 1)

            deleted = pg.admin_purge_time_range(start_ts=t_start, end_ts=t_end, layers=["l1", "l3"], zone="biuro", dry_run=False)
            self.assertGreaterEqual(deleted["l1"], 1)
            self.assertGreaterEqual(deleted["l3"], 1)

            # Confirm vault row still exists in PostgreSQL untouched!
            with pg._tx() as cur:
                cur.execute("SELECT COUNT(*) FROM memory_l3 WHERE fact_id = %s", (vault_l3_id,))
                self.assertEqual(int(cur.fetchone()[0]), 1)
                cur.execute("SELECT COUNT(*) FROM memory_l1 WHERE utterance_id = %s", (l1_id,))
                self.assertEqual(int(cur.fetchone()[0]), 0)
        finally:
            with pg._tx() as cur:
                cur.execute("DELETE FROM memory_l1 WHERE utterance_id = %s", (l1_id,))
                cur.execute("DELETE FROM memory_l3 WHERE fact_id IN (%s, %s)", (pub_l3_id, vault_l3_id))

    def test_live_kg_crud_rename_propagation_vault_isolation_and_wipe_preview(self) -> None:
        pg = PostgresStore()
        e1_name = "Test_Dr_Kaczmarek_Old_8844"
        e1_new = "Test_Dr_Kaczmarek_New_8844"
        priv_name = "Test_Private_Vault_Entity_8844"
        created_e_ids: list[int] = []
        created_r_ids: list[int] = []
        priv_e_id: int | None = None

        try:
            # Seed a private KG entity directly to prove Admin KG endpoints NEVER expose/modify it
            with pg._tx() as cur:
                cur.execute(
                    "INSERT INTO kg_entities (kind, name, scope) VALUES ('person', %s, 'PRIVATE:przemek') RETURNING entity_id",
                    (priv_name,),
                )
                priv_e_id = int(cur.fetchone()[0])

            # 1. Create public entity + relation via Admin KG CRUD
            e1 = pg.admin_kg_create_entity(kind="person", name=e1_name, aliases=["okulista"])
            created_e_ids.append(e1["entity_id"])
            r1 = pg.admin_kg_create_relation(subject_name="Romek", predicate="test_wizyta_8844", object_name=e1_name, confirmed=False)
            created_r_ids.append(r1["relation_id"])

            # 2. List must include public entity & relation, NEVER PRIVATE:przemek entity!
            kg = pg.admin_kg_list(query="8844")
            e_names = [x["name"] for x in kg["entities"]]
            self.assertIn(e1_name, e_names)
            self.assertNotIn(priv_name, e_names)

            # 3. Attempting to update or delete PRIVATE:przemek entity MUST raise PermissionError
            with self.assertRaises(PermissionError):
                pg.admin_kg_update_entity(priv_e_id, kind="person", name="Hacked", aliases=[])
            with self.assertRaises(PermissionError):
                pg.admin_kg_delete_entity(priv_e_id)

            # 4. Renaming entity MUST propagate to kg_relations cleanly
            upd = pg.admin_kg_update_entity(e1["entity_id"], kind="person", name=e1_new, aliases=["okulista", "specjalista"], rename_relations=True)
            self.assertEqual(upd["relations_updated"], 1)
            kg2 = pg.admin_kg_list(query="8844")
            self.assertEqual(kg2["relations"][0]["object_name"], e1_new)

            # 5. Update relation confirmed flag & delete entity with cascade relations
            upd_r = pg.admin_kg_update_relation(r1["relation_id"], subject_name="Romek", predicate="test_wizyta_8844", object_name=e1_new, confirmed=True)
            self.assertTrue(upd_r["confirmed"])
            del_res = pg.admin_kg_delete_entity(e1["entity_id"], delete_relations=True)
            self.assertTrue(del_res["deleted"])
            self.assertEqual(del_res["relations_deleted"], 1)

            # 6. Wipe-all preview runs cleanly against live PG without modifying any data
            wprev = pg.admin_wipe_all_memory(dry_run=True)
            self.assertTrue(wprev["dry_run"])
            self.assertTrue(wprev["chat_logins_preserved"])
            self.assertIn("kg_entities", wprev["counts"])
        finally:
            with pg._tx() as cur:
                if created_r_ids:
                    cur.execute("DELETE FROM kg_relations WHERE relation_id = ANY(%s)", (created_r_ids,))
                cur.execute("DELETE FROM kg_relations WHERE predicate = 'test_wizyta_8844'")
                all_e = created_e_ids + ([priv_e_id] if priv_e_id is not None else [])
                if all_e:
                    cur.execute("DELETE FROM kg_entities WHERE entity_id = ANY(%s)", (all_e,))

    def test_live_l2_hybrid_search_and_chat_batch_compression_flags(self) -> None:
        from orchestrator.embeddings import HashingPolishEmbedder

        pg = PostgresStore()
        emb = HashingPolishEmbedder()
        sid_old = "l2:test:hist_search_9921"
        sid_cur = "l2:test:cur_search_9921"
        ext_id = "test_compress_msg_9921"
        msg_id: int | None = None
        try:
            st_old = {
                "participants": ["Marta", "Przemek"],
                "topic": "Remont tarasu drewnianego",
                "decisions": ["Wybrano modrzew syberyjski, realizacja w czerwcu."],
                "tasks": [{"who": "Przemek", "what": "zamówić deski modrzewiowe", "when": "maj"}],
                "open_questions": [],
                "positions": [],
            }
            pg.upsert_l2_state(
                session_id=sid_old,
                zone="chat:whatsapp",
                state=st_old,
                embedding=emb.embed_passage("Temat: Remont tarasu drewnianego. Wybrano modrzew syberyjski."),
            )
            pg.upsert_l2_state(
                session_id=sid_cur,
                zone="biuro",
                state={"participants": ["Przemek"], "topic": "Bieżąca sesja tarasu", "decisions": ["test"], "tasks": [], "open_questions": [], "positions": []},
                embedding=emb.embed_passage("Bieżąca sesja tarasu"),
            )
            hits = pg.search_memory_l2(
                "Co ustaliliśmy o remoncie tarasu i modrzewiu?",
                limit=4,
                query_embedding=emb.embed_query("remont tarasu modrzew"),
                exclude_session_ids=[sid_cur],
            )
            sids = [h["session_id"] for h in hits]
            self.assertIn(sid_old, sids)
            self.assertNotIn(sid_cur, sids)

            # Verify uncompressed chat batch fetch + idempotent compression marking
            msg_id = pg.save_archived_message(
                platform="whatsapp",
                external_event_id=ext_id,
                chat_id="!test_chat_9921:alfred.local",
                chat_name="TestChat9921",
                is_group=False,
                sender_name="Tomek",
                owner_user_id="przemek",
                content="Testowa wiadomość o remoncie tarasu modrzewiowego 9921.",
            )
            self.assertIsNotNone(msg_id)
            batches = pg.fetch_uncompressed_chat_batches(max_batches=500, platform="whatsapp")
            found = [b for b in batches if b["chat_id"] == "!test_chat_9921:alfred.local"]
            self.assertEqual(len(found), 1)
            self.assertEqual(pg.mark_messages_compressed_to_l2([int(msg_id)], sid_old), 1)
            batches_after = pg.fetch_uncompressed_chat_batches(max_batches=500, platform="whatsapp")
            self.assertFalse(any(b["chat_id"] == "!test_chat_9921:alfred.local" for b in batches_after))
        finally:
            with pg._tx() as cur:
                cur.execute("DELETE FROM memory_l2 WHERE session_id IN (%s, %s)", (sid_old, sid_cur))
                if msg_id is not None:
                    cur.execute("DELETE FROM messages_archive WHERE msg_id = %s", (msg_id,))

    def test_live_full_lineage_l1_to_l2_to_l3_and_incremental_watermarks(self) -> None:
        pg = PostgresStore()
        ext_uid = "test_lineage_l1_9933"
        sid1 = "l2:test:lineage_a_9933"
        sid2 = "l2:test:lineage_b_9933"
        l1_id: int | None = None
        pub_fid: int | None = None
        priv_fid: int | None = None
        try:
            # 1. L1 saved unlinked -> appears in fetch_uncompressed_l1_batches -> link_l1_to_l2_session
            l1_id = pg.save_l1_utterance(
                zone="biuro",
                speaker="przemek",
                text="Testowa wypowiedź lineage 9933.",
                external_utterance_id=ext_uid,
            )
            unlinked = pg.fetch_uncompressed_l1_batches(max_batches=50, zone="biuro")
            self.assertTrue(any(u["utterance_id"] == l1_id for b in unlinked for u in b["utterances"]))

            pg.upsert_l2_state(
                session_id=sid1,
                zone="biuro",
                state={"participants": ["przemek"], "topic": "Lineage Test A 9933", "decisions": ["Fakt 9933."], "tasks": [], "open_questions": [], "positions": []},
            )
            pg.upsert_l2_state(
                session_id=sid2,
                zone="chat:whatsapp",
                state={"participants": ["przemek", "marta"], "topic": "Lineage Test B 9933", "decisions": ["Potwierdzenie 9933."], "tasks": [], "open_questions": [], "positions": []},
            )
            self.assertEqual(pg.link_l1_to_l2_session(sid1, external_utterance_ids=[ext_uid]), 1)

            # 2. Whisper 2nd-pass refinement on linked L1 MUST flag memory_l2.needs_recompress = TRUE!
            self.assertTrue(pg.apply_l1_refinement(external_utterance_id=ext_uid, text_refined="Poprawiona wypowiedź 9933.", stt_model_refined="whisper-turbo"))
            recomp = pg.fetch_l2_needing_recompress(limit=20)
            self.assertTrue(any(r["session_id"] == sid1 for r in recomp))
            pg.clear_l2_recompress_flag(sid1)

            # 3. M:N L2 -> L3 lineage (extracted + corroborated confidence bump) + vault isolation!
            pub_fid = pg.save_l3_fact_candidate(
                scope="HOUSEHOLD",
                owner_id="przemek",
                category="home",
                content="Jawny fakt lineage 9933.",
                source="[dreaming:manual] 9933",
                confidence=0.80,
                confirmed=False,
            )
            priv_fid = pg.save_l3_fact_candidate(
                scope="PRIVATE:przemek",
                owner_id="przemek",
                category="gift",
                content="Tajny fakt lineage 9933.",
                source="[dreaming:manual] 9933",
                flags=["SECRET"],
                confirmed=False,
            )
            self.assertEqual(pg.link_l3_to_l2_sources(pub_fid, [sid1], relation_type="extracted"), 1)
            self.assertEqual(pg.link_l3_to_l2_sources(pub_fid, [sid2], relation_type="corroborated"), 1)
            self.assertEqual(pg.link_l3_to_l2_sources(priv_fid, [sid1], relation_type="extracted"), 1)

            # Confidence bumped 0.80 -> 0.85, and admin_browse_memory shows both L2 sources for pub_fid and l3_count=1 (vault excluded!) for sid1
            l3_browse = pg.admin_browse_memory("l3", limit=20, query="9933")
            pub_row = next(r for r in l3_browse if r["id"] == pub_fid)
            self.assertAlmostEqual(pub_row["confidence"], 0.85, places=2)
            self.assertEqual({s["session_id"] for s in pub_row["source_l2"]}, {sid1, sid2})
            self.assertFalse(any(r["id"] == priv_fid for r in l3_browse))

            l2_browse = pg.admin_browse_memory("l2", limit=20, query="9933")
            sid1_row = next(r for r in l2_browse if r["id"] == sid1)
            self.assertEqual(sid1_row["l1_count"], 1)
            self.assertEqual(sid1_row["l3_count"], 1)  # priv_fid strictly excluded!

            # 4. Incremental consolidation watermark skips already-consolidated L2 threads!
            self.assertEqual(pg.mark_l2_consolidated([sid1], deep=False), 1)
            pending = pg.fetch_l2_for_consolidation(days=7, only_pending=True, deep=False)
            p_sids = {r["session_id"] for r in pending}
            self.assertNotIn(sid1, p_sids)
            self.assertIn(sid2, p_sids)

            qsum = pg.dreaming_queue_summary()
            self.assertGreaterEqual(qsum["l3_linked_sources"], 2)
        finally:
            with pg._tx() as cur:
                if l1_id is not None:
                    cur.execute("DELETE FROM memory_l1 WHERE utterance_id = %s", (l1_id,))
                fids = [x for x in (pub_fid, priv_fid) if x is not None]
                if fids:
                    cur.execute("DELETE FROM memory_l3 WHERE fact_id = ANY(%s)", (fids,))
                cur.execute("DELETE FROM memory_l2 WHERE session_id IN (%s, %s)", (sid1, sid2))

    def test_live_cascading_reclassify_l3_to_l2_l1_messages_and_kg(self) -> None:
        pg = PostgresStore()
        tag = "RECLASS_9944"
        sid = f"l2:test:reclass_{tag}"
        ext_uid = f"reclass_l1_{tag}"
        ext_mid = f"reclass_msg_{tag}"
        l1_id: int | None = None
        msg_id: int | None = None
        fid: int | None = None
        ent_id: int | None = None
        rel_pub_id: int | None = None
        rel_priv_id: int | None = None
        try:
            # Build full linked chain: L1 utterance + archived chat message -> L2 thread -> L3 fact (via memory_l3_sources)
            l1_id = pg.save_l1_utterance(zone="biuro", speaker="przemek", text=f"Rozmowa testowa {tag}", external_utterance_id=ext_uid)
            pg.upsert_l2_state(
                session_id=sid,
                zone="biuro",
                state={"participants": ["przemek"], "topic": f"Temat {tag}", "decisions": [f"Decyzja {tag}"], "tasks": [], "open_questions": [], "positions": []},
            )
            pg.link_l1_to_l2_session(sid, external_utterance_ids=[ext_uid])
            msg_id = pg.save_archived_message(
                platform="whatsapp",
                external_event_id=ext_mid,
                chat_id=f"!reclass_{tag}:alfred.local",
                chat_name=f"Chat {tag}",
                is_group=True,
                sender_name="Przemek",
                owner_user_id="przemek",
                scope="HOUSEHOLD",
                content=f"Wiadomość czatowa {tag}",
            )
            assert msg_id is not None
            pg.mark_messages_compressed_to_l2([msg_id], sid)
            fid = pg.save_l3_fact_candidate(
                scope="HOUSEHOLD",
                owner_id="przemek",
                category="home",
                content=f"Fakt do przekwalifikowania {tag}",
                source=f"[test] {tag}",
                confirmed=True,
            )
            pg.link_l3_to_l2_sources(fid, [sid], relation_type="extracted")

            # 1. Dry-run preview shows exact linked counts without mutating DB
            prev = pg.reclassify_memory_item(layer="l3", item_id=fid, preset="secret_przemek", cascade=True, dry_run=True)
            self.assertTrue(prev["dry_run"])
            self.assertEqual(prev["counts"]["l3"], 1)
            self.assertEqual(prev["counts"]["l2"], 1)
            self.assertEqual(prev["counts"]["l1"], 1)
            self.assertEqual(prev["counts"]["messages"], 1)

            # 2. Execute cascade HOUSEHOLD -> secret_przemek (PRIVATE:przemek + SECRET): all 4 tables MUST update!
            res_sec = pg.reclassify_memory_item(layer="l3", item_id=fid, preset="secret_przemek", cascade=True, dry_run=False)
            self.assertEqual(res_sec["target"]["scope"], "PRIVATE:przemek")
            with pg._tx() as cur:
                cur.execute("SELECT scope, flags, hidden_from FROM memory_l3 WHERE fact_id = %s", (fid,))
                r3 = cur.fetchone()
                self.assertEqual(r3[0], "PRIVATE:przemek")
                self.assertIn("SECRET", r3[1])
                self.assertIn("marta", r3[2])

                cur.execute("SELECT scope, flags, hidden_from FROM memory_l2 WHERE session_id = %s", (sid,))
                r2 = cur.fetchone()
                self.assertEqual(r2[0], "PRIVATE:przemek")
                self.assertIn("SECRET", r2[1])

                cur.execute("SELECT scope, flags, hidden_from FROM memory_l1 WHERE utterance_id = %s", (l1_id,))
                r1 = cur.fetchone()
                self.assertEqual(r1[0], "PRIVATE:przemek")
                self.assertIn("SECRET", r1[1])

                cur.execute("SELECT scope, flags FROM messages_archive WHERE msg_id = %s", (msg_id,))
                rm = cur.fetchone()
                self.assertEqual(rm[0], "PRIVATE:przemek")
                self.assertIn("SECRET", rm[1])

            # 3. Normal mode (allow_vault_source=False) MUST block modifying an existing vault item!
            with self.assertRaises(PermissionError):
                pg.reclassify_memory_item(layer="l3", item_id=fid, preset="public", cascade=True, dry_run=False, allow_vault_source=False)

            # 4. Debug mode (allow_vault_source=True) can move it back to RELATIVES and PUBLIC across all 4 tables
            pg.reclassify_memory_item(layer="l3", item_id=fid, preset="relatives", cascade=True, dry_run=False, allow_vault_source=True)
            with pg._tx() as cur:
                cur.execute("SELECT scope, flags FROM memory_l3 WHERE fact_id = %s", (fid,))
                sc, fl = cur.fetchone()
                self.assertEqual(sc, "HOUSEHOLD")
                self.assertEqual(set(fl), {"RELATIVES", "CARETAKER"})
                cur.execute("SELECT scope, flags FROM memory_l2 WHERE session_id = %s", (sid,))
                sc, fl = cur.fetchone()
                self.assertEqual(sc, "HOUSEHOLD")
                self.assertEqual(set(fl), {"RELATIVES", "CARETAKER"})
                cur.execute("SELECT scope, flags FROM memory_l1 WHERE utterance_id = %s", (l1_id,))
                sc, fl = cur.fetchone()
                self.assertEqual(sc, "HOUSEHOLD")
                self.assertEqual(set(fl), {"RELATIVES", "CARETAKER"})
                cur.execute("SELECT scope, flags FROM messages_archive WHERE msg_id = %s", (msg_id,))
                sc, fl = cur.fetchone()
                self.assertEqual(sc, "HOUSEHOLD")
                self.assertEqual(set(fl), {"RELATIVES", "CARETAKER"})

            pg.reclassify_memory_item(layer="l3", item_id=fid, preset="public", cascade=True, dry_run=False, allow_vault_source=False)
            with pg._tx() as cur:
                cur.execute("SELECT flags FROM memory_l3 WHERE fact_id = %s", (fid,))
                self.assertIn("PUBLIC", cur.fetchone()[0])
                cur.execute("SELECT flags FROM memory_l1 WHERE utterance_id = %s", (l1_id,))
                self.assertIn("PUBLIC", cur.fetchone()[0])

            # 5. KG entity cascade respects vault boundary in normal mode (leaves PRIVATE relation untouched!)
            ent = pg.admin_kg_create_entity(kind="object", name=f"Obiekt_{tag}", aliases=[])
            ent_id = ent["entity_id"]
            rel_pub = pg.admin_kg_create_relation(subject_name="Romek", predicate=f"lubi_{tag}", object_name=f"Obiekt_{tag}", confirmed=True)
            rel_pub_id = rel_pub["relation_id"]
            with pg._tx() as cur:
                cur.execute(
                    "INSERT INTO kg_relations (subject_name, predicate, object_name, scope, created_by, confirmed) VALUES (%s, %s, %s, 'PRIVATE:przemek', 'test', true) RETURNING relation_id",
                    ("Przemek", f"ukrywa_{tag}", f"Obiekt_{tag}"),
                )
                rel_priv_id = int(cur.fetchone()[0])

            kg_res = pg.reclassify_memory_item(layer="kg_entity", item_id=ent_id, preset="private_marta", cascade=True, dry_run=False, allow_vault_source=False)
            self.assertEqual(kg_res["counts"]["kg_relations"], 1)  # only the HOUSEHOLD relation, NOT PRIVATE:przemek!
            with pg._tx() as cur:
                cur.execute("SELECT scope FROM kg_entities WHERE entity_id = %s", (ent_id,))
                self.assertEqual(cur.fetchone()[0], "PRIVATE:marta")
                cur.execute("SELECT scope FROM kg_relations WHERE relation_id = %s", (rel_pub_id,))
                self.assertEqual(cur.fetchone()[0], "PRIVATE:marta")
                cur.execute("SELECT scope FROM kg_relations WHERE relation_id = %s", (rel_priv_id,))
                self.assertEqual(cur.fetchone()[0], "PRIVATE:przemek")  # untouched!
        finally:
            with pg._tx() as cur:
                if l1_id is not None:
                    cur.execute("DELETE FROM memory_l1 WHERE utterance_id = %s", (l1_id,))
                if msg_id is not None:
                    cur.execute("DELETE FROM messages_archive WHERE msg_id = %s", (msg_id,))
                if fid is not None:
                    cur.execute("DELETE FROM memory_l3 WHERE fact_id = %s", (fid,))
                cur.execute("DELETE FROM memory_l2 WHERE session_id = %s", (sid,))
                rids = [x for x in (rel_pub_id, rel_priv_id) if x is not None]
                if rids:
                    cur.execute("DELETE FROM kg_relations WHERE relation_id = ANY(%s)", (rids,))
                if ent_id is not None:
                    cur.execute("DELETE FROM kg_entities WHERE entity_id = %s", (ent_id,))

    def test_live_kg_node_context_entity_merge_and_flag_filter(self) -> None:
        pg = PostgresStore()
        tag = "MERGE_9955"
        e_src_id = None
        e_dst_id = None
        e_other_id = None
        f_rel_id = None
        f_sec_id = None
        r_ids: list[int] = []
        try:
            e_dst = pg.admin_kg_create_entity(kind="person", name=f"Doktor_{tag}", aliases=["lekarz"])
            e_dst_id = e_dst["entity_id"]
            e_src = pg.admin_kg_create_entity(kind="person", name=f"DrDup_{tag}", aliases=["okulista"])
            e_src_id = e_src["entity_id"]
            e_other = pg.admin_kg_create_entity(kind="place", name=f"Klinika_{tag}", aliases=[])
            e_other_id = e_other["entity_id"]

            r1 = pg.admin_kg_create_relation(subject_name=f"DrDup_{tag}", predicate=f"pracuje_w_{tag}", object_name=f"Klinika_{tag}", confirmed=True)
            r2 = pg.admin_kg_create_relation(subject_name=f"DrDup_{tag}", predicate=f"ten_sam_{tag}", object_name=f"Doktor_{tag}", confirmed=False)
            r_ids.extend([r1["relation_id"], r2["relation_id"]])

            f_rel_id = pg.save_l3_fact_candidate(
                scope="HOUSEHOLD", owner_id="przemek", category="health",
                content=f"Doktor_{tag} przyjmuje w Klinika_{tag}.",
                source=f"[test] {tag}", flags=["RELATIVES"], confirmed=True,
            )
            f_sec_id = pg.save_l3_fact_candidate(
                scope="PRIVATE:przemek", owner_id="przemek", category="health",
                content=f"Tajna notatka o Doktor_{tag}.",
                source=f"[test] {tag}", flags=["SECRET"], confirmed=True,
            )

            # 1. Node context cross-links L3 facts while isolating vaults when include_vaults=False
            nc_pub = pg.admin_kg_node_context(name=f"Doktor_{tag}", include_vaults=False)
            self.assertEqual([f["id"] for f in nc_pub["l3_facts"]], [f_rel_id])
            nc_dbg = pg.admin_kg_node_context(name=f"Doktor_{tag}", include_vaults=True)
            self.assertEqual({f["id"] for f in nc_dbg["l3_facts"]}, {f_rel_id, f_sec_id})

            # 2. FLAG:RELATIVES filter returns only RELATIVES-flagged fact
            rel_rows = pg.admin_browse_memory("l3", query=tag, include_vaults=True, scope_filter="FLAG:RELATIVES")
            self.assertEqual([r["id"] for r in rel_rows], [f_rel_id])

            # 3. Entity merge combines aliases, adds old name as alias, removes self-loop, repoints relation, deletes source
            mg = pg.admin_kg_merge_entities(source_entity_id=e_src_id, target_entity_id=e_dst_id, allow_vaults=False)
            self.assertEqual(mg["merged_into_name"], f"Doktor_{tag}")
            self.assertEqual(mg["relations_updated"], 1)
            self.assertEqual(mg["duplicates_removed"], 1)
            self.assertIn(f"DrDup_{tag}", mg["aliases"])
            self.assertIn("okulista", mg["aliases"])
            with pg._tx() as cur:
                cur.execute("SELECT COUNT(*) FROM kg_entities WHERE entity_id = %s", (e_src_id,))
                self.assertEqual(int(cur.fetchone()[0]), 0)
                cur.execute("SELECT subject_name FROM kg_relations WHERE relation_id = %s", (r1["relation_id"],))
                self.assertEqual(cur.fetchone()[0], f"Doktor_{tag}")
        finally:
            with pg._tx() as cur:
                cur.execute("DELETE FROM kg_relations WHERE predicate LIKE %s", (f"%{tag}%",))
                eids = [x for x in (e_src_id, e_dst_id, e_other_id) if x is not None]
                if eids:
                    cur.execute("DELETE FROM kg_entities WHERE entity_id = ANY(%s)", (eids,))
                fids = [x for x in (f_rel_id, f_sec_id) if x is not None]
                if fids:
                    cur.execute("DELETE FROM memory_l3 WHERE fact_id = ANY(%s)", (fids,))

    def test_live_memory_lineage_l3_and_l2_sources_and_cross_filters(self) -> None:
        pg = PostgresStore()
        tag = "LINSRC_9966"
        sid = f"l2:test:linsrc_{tag}"
        ext_uid = f"linsrc_l1_{tag}"
        ext_mid = f"linsrc_msg_{tag}"
        l1_id = None
        msg_id = None
        dig_id = None
        fid = None
        try:
            l1_id = pg.save_l1_utterance(zone="biuro", speaker="przemek", text=f"Rozmowa źródłowa {tag}", external_utterance_id=ext_uid)
            pg.upsert_l2_state(
                session_id=sid,
                zone="chat:whatsapp",
                state={"participants": ["Przemek", "Marta"], "topic": f"Wątek {tag}", "decisions": [f"Ustalenie {tag}"], "tasks": [], "open_questions": [], "positions": []},
            )
            pg.link_l1_to_l2_session(sid, external_utterance_ids=[ext_uid])
            msg_id = pg.save_archived_message(
                platform="whatsapp",
                external_event_id=ext_mid,
                chat_id=f"!lin_{tag}:alfred.local",
                chat_name=f"Przedszkole {tag}",
                is_group=True,
                sender_name="Pani Ania",
                owner_user_id="przemek",
                scope="HOUSEHOLD",
                content=f"Wiadomość źródłowa WA {tag}",
            )
            assert msg_id is not None
            pg.mark_messages_compressed_to_l2([msg_id], sid)
            dig_id = pg.save_message_digest(
                platform="whatsapp",
                chat_id=f"!lin_{tag}:alfred.local",
                chat_name=f"Przedszkole {tag}",
                owner_user_id="przemek",
                scope="HOUSEHOLD",
                action_today=True,
                urgency="high",
                summary=f"Streszczenie źródłowe {tag}",
                deadline="2026-12-27",
                source_msg_ids=[msg_id],
            )
            fid = pg.save_l3_fact_candidate(
                scope="HOUSEHOLD", owner_id="przemek", category="family",
                content=f"Fakt końcowy L3 {tag}", source=f"[dreaming] {tag}", confirmed=True,
            )
            pg.link_l3_to_l2_sources(fid, [sid], relation_type="extracted")

            # 1. L3 browse row exposes l1_count, chat_msg_count, chat_platforms & source_l2
            l3_rows = pg.admin_browse_memory("l3", query=f"session:{sid}", include_vaults=True)
            self.assertEqual(len(l3_rows), 1)
            self.assertEqual(l3_rows[0]["id"], fid)
            self.assertEqual(l3_rows[0]["l1_count"], 1)
            self.assertEqual(l3_rows[0]["chat_msg_count"], 1)
            self.assertEqual(l3_rows[0]["chat_platforms"], ["whatsapp"])

            # 2. L2 browse row exposes l1_count, chat_msg_count, digest_count, l3_count & fact:<id> filter!
            l2_rows = pg.admin_browse_memory("l2", query=f"fact:{fid}", include_vaults=True)
            self.assertEqual(len(l2_rows), 1)
            self.assertEqual(l2_rows[0]["id"], sid)
            self.assertEqual(l2_rows[0]["l1_count"], 1)
            self.assertEqual(l2_rows[0]["chat_msg_count"], 1)
            self.assertEqual(l2_rows[0]["digest_count"], 1)
            self.assertEqual(l2_rows[0]["l3_count"], 1)

            # 3. Direct cross-layer jumps using fact:<id> and session:<sid> work across L1, messages, digests!
            self.assertEqual([r["id"] for r in pg.admin_browse_memory("l1", query=f"fact:{fid}", include_vaults=True)], [l1_id])
            self.assertEqual([r["id"] for r in pg.admin_browse_memory("messages", query=f"fact:{fid}", include_vaults=True)], [msg_id])
            self.assertEqual([r["id"] for r in pg.admin_browse_memory("digests", query=f"fact:{fid}", include_vaults=True)], [dig_id])
            self.assertEqual([r["id"] for r in pg.admin_browse_memory("messages", query=f"session:{sid}", include_vaults=True)], [msg_id])

            # 4. Full lineage tree API for L3 and L2
            lin3 = pg.admin_memory_lineage(layer="l3", item_id=fid, include_vaults=True)
            self.assertEqual(lin3["counts"], {"l2": 1, "l1": 1, "messages": 1, "digests": 1})
            self.assertEqual(lin3["l2_threads"][0]["session_id"], sid)
            self.assertEqual(lin3["l1_utterances"][0]["id"], l1_id)
            self.assertEqual(lin3["chat_messages"][0]["id"], msg_id)
            self.assertEqual(lin3["digests"][0]["id"], dig_id)

            lin2 = pg.admin_memory_lineage(layer="l2", item_id=sid, include_vaults=True)
            self.assertEqual(lin2["counts"], {"l1": 1, "messages": 1, "digests": 1, "l3": 1})
            self.assertEqual(lin2["l3_facts"][0]["id"], fid)
        finally:
            with pg._tx() as cur:
                if dig_id is not None:
                    cur.execute("DELETE FROM message_digests WHERE digest_id = %s", (dig_id,))
                if msg_id is not None:
                    cur.execute("DELETE FROM messages_archive WHERE msg_id = %s", (msg_id,))
                if l1_id is not None:
                    cur.execute("DELETE FROM memory_l1 WHERE utterance_id = %s", (l1_id,))
                if fid is not None:
                    cur.execute("DELETE FROM memory_l3 WHERE fact_id = %s", (fid,))
                cur.execute("DELETE FROM memory_l2 WHERE session_id = %s", (sid,))

    def test_live_all_databases_overview_and_selective_audit_preview_nondestructive(self) -> None:
        """Strictly read-only live PostgreSQL test across all 4 DBs (alfred, synapse, mautrix_whatsapp, mautrix_meta)."""
        pg = PostgresStore()
        ov_pub = pg.admin_all_databases_overview(include_vaults=False)
        self.assertTrue(ov_pub["alfred"]["available"])
        self.assertGreater(ov_pub["alfred"]["size_bytes"], 0)
        self.assertNotIn("vault_access_log", ov_pub["alfred"]["counts"])
        self.assertTrue(ov_pub["synapse"]["available"])
        self.assertGreater(ov_pub["synapse"]["tables"], 0)
        self.assertTrue(ov_pub["mautrix_whatsapp"]["available"])
        self.assertTrue(ov_pub["mautrix_meta"]["available"])

        ov_dbg = pg.admin_all_databases_overview(include_vaults=True)
        self.assertIn("vault_access_log", ov_dbg["alfred"]["counts"])
        self.assertGreaterEqual(ov_dbg["alfred"]["total_rows"], ov_pub["alfred"]["total_rows"])

        sel_prev = pg.admin_selective_wipe(categories=["audit", "overrides"], dry_run=True, include_vaults=False)
        self.assertTrue(sel_prev["dry_run"])
        self.assertIn("actions_log", sel_prev["counts"])
        self.assertIn("chat_scope_overrides", sel_prev["counts"])


class TestAdminUnifiedAudioGatewayProxy(unittest.TestCase):
    def test_admin_ui_proxies_stt_biometrics_and_dual_pass_through_unified_audio_gateway(self) -> None:
        """Admin UI routes browser audio through the EXACT SAME AudioGateway HTTP Push API as Wyse
        with ZERO duplicate local STT models loaded inside admin-ui."""
        from audio.edge_streamer import pcm16_to_wav_bytes
        from audio.gateway import AudioGateway, AudioGatewayHTTPServer
        from audio.speaker_id import SpeakerIdentifier
        from audio.stt import DualPassPolicy, DualPassTranscriber, MockSTTBackend

        class _MemL1Stream:
            def __init__(self) -> None:
                self.events: list[dict] = []
                self._lock = threading.Lock()

            def publish(self, **kw) -> str:
                with self._lock:
                    self.events.append(dict(kw))
                    return f"{len(self.events)}-0"

            def publish_refined(self, **kw) -> str:
                return self.publish(event="utterance_refined", **kw)

        fast = MockSTTBackend("parakeet-tdt-0.6b-v3", lambda _p: ("Kupimy jutro jabka w Biedronce.", 0.84))
        accurate = MockSTTBackend(
            "faster-whisper:large-v3-turbo",
            lambda _p: ("Kupimy jutro dwa kilo jabłek w Biedronce.", 0.97),
        )
        transcriber = DualPassTranscriber(
            fast=fast,
            accurate=accurate,
            policy=DualPassPolicy(mode="always", min_refine_ms=300),
        )

        with tempfile.TemporaryDirectory() as td:
            vp_path = Path(td) / "profiles.json"
            gw_sid = SpeakerIdentifier(
                extractor=lambda pcm: [0.0, 1.0, 0.0] if len(pcm) >= 640 else [],
                threshold=0.60,
                min_margin=0.06,
                model_name="mock-campplus",
                profiles_path=vp_path,
            )
            gw_sid.enroll("marta", b"\x01\x02" * 8000)
            gw_sid.save_profiles()

            gw_stream = _MemL1Stream()
            gw = AudioGateway(
                sources=[],
                transcriber=transcriber,
                l1_stream=gw_stream,
                speaker_identifier=gw_sid,
            )
            gw.start()
            http_srv = AudioGatewayHTTPServer(gw, host="127.0.0.1", port=0)
            http_srv.start()

            fake_pg = _FakePG()
            fake_r = _FakeRedis()
            env_file = Path(td) / ".env"
            env_file.write_text("ALFRED_SPEAKER_THRESHOLD=0.60\n", encoding="utf-8")

            ctx = AlfredAdminContext(
                pg=fake_pg,  # type: ignore[arg-type]
                env_path=env_file,
                docker=DockerUnixClient("/nonexistent/docker.sock"),
                gemini=_FakeGemini(),  # type: ignore[arg-type]
                bridges=_FakeBridges(),  # type: ignore[arg-type]
                speaker_identifier=gw_sid,
                audio_gateway_url=f"http://127.0.0.1:{http_srv.bound_port}",
                enable_embedder=False,
            )
            ctx.privacy_store._r = fake_r
            ctx.redis_l1._r = fake_r
            ctx.l1_stream = gw_stream  # type: ignore[assignment]
            try:
                self.assertTrue(ctx._use_remote_audio_gateway())
                self.assertIsNone(ctx._stt_backend)
                self.assertIsNone(ctx._stt_accurate_backend)

                st = ctx.audio_status()
                self.assertEqual(st["stt_pipeline"], "unified_audio_gateway")
                self.assertTrue(st["audio_gateway_ok"])
                self.assertTrue(st["stt_dual_pass"])
                self.assertEqual(st["stt_accurate_model"], "faster-whisper:large-v3-turbo")

                # Feed 16 kHz mono WAV through Admin continuous listening with speaker="auto" & save_to_memory=True
                wav = pcm16_to_wav_bytes(b"\x10\x05" * 16000)  # 1.0 s audio
                res = ctx.process_continuous_audio_bytes(
                    wav,
                    speaker="auto",
                    zone="kuchnia",
                    house_mode="FAMILY",
                    save_to_memory=True,
                )
                self.assertEqual(res["pipeline"], "unified_audio_gateway")
                self.assertEqual(res["action"], "ambient_recorded")
                self.assertEqual(res["speaker"], "marta")
                self.assertEqual(res["speaker_name"], "Marta")
                self.assertTrue(res["refine_pending"])
                self.assertEqual(res["refine_model"], "faster-whisper:large-v3-turbo")
                self.assertEqual(fake_pg.saved_l1[-1]["speaker"], "marta")
                self.assertEqual(fake_pg.saved_l1[-1]["stt_model_fast"], "parakeet-tdt-0.6b-v3")

                # Wait for background Pass 2 inside AudioGateway to finish and publish utterance_refined!
                jid = res["refine_job_id"]
                deadline = time.time() + 4.0
                job = {}
                while time.time() < deadline:
                    jobs = ctx.get_stt_refinements([jid])
                    job = jobs.get(jid) or {}
                    if job.get("status") == "done":
                        break
                    time.sleep(0.05)

                self.assertEqual(job.get("status"), "done")
                self.assertTrue(job.get("changed"))
                self.assertEqual(job.get("text_refined"), "Kupimy jutro dwa kilo jabłek w Biedronce.")
                self.assertTrue(job.get("l1_applied"))
                refined_events = [e for e in gw_stream.events if e.get("event") == "utterance_refined"]
                self.assertEqual(len(refined_events), 1)
                self.assertEqual(refined_events[0]["text"], "Kupimy jutro dwa kilo jabłek w Biedronce.")
                # Confirm ZERO local STT models were ever loaded inside admin-ui!
                self.assertIsNone(ctx._stt_backend)
                self.assertIsNone(ctx._stt_accurate_backend)
                self.assertEqual(gw.stats["ingested_admin"], 1)
            finally:
                http_srv.stop()
                gw.stop()


class TestUnknownSpeakerClustersAndRetroactivePromotion(unittest.TestCase):
    def test_unknown_cluster_wake_block_promote_to_person_and_subsequent_wake_allowed_via_http(self) -> None:
        """Full HTTP E2E: unknown speaker -> Osoba#1 (Resident-Only Wake BLOCKED!) -> passive WAVs
        -> POST /clusters/promote -> voiceprint created + retroactive rewrite -> next wake ALLOWED!"""
        from audio.edge_streamer import pcm16_to_wav_bytes
        from audio.gateway import AudioGateway, AudioGatewayHTTPServer
        from audio.speaker_id import SpeakerIdentifier
        from audio.stt import DualPassPolicy, DualPassTranscriber, MockSTTBackend

        class _MemStream:
            def __init__(self) -> None:
                self.events: list[dict] = []

            def publish(self, **kw) -> str:
                self.events.append(kw)
                return f"{len(self.events)}-0"

            def publish_refined(self, **kw) -> str:
                return self.publish(event="utterance_refined", **kw)

        class _RetroPG(_FakePG):
            def __init__(self) -> None:
                super().__init__()
                self.promote_calls: list[tuple[str, str, str, bool]] = []

            def admin_promote_speaker_cluster(
                self, cluster_id: str, target_person_id: str, target_display_name: str, *, allow_vaults: bool = False
            ) -> dict:
                self.promote_calls.append((cluster_id, target_person_id, target_display_name, allow_vaults))
                l1_cnt = 0
                for row in self.saved_l1:
                    if str(row.get("speaker") or "").lower() == cluster_id:
                        row["speaker"] = target_person_id
                        l1_cnt += 1
                return {
                    "ok": True,
                    "cluster_id": cluster_id,
                    "target_person_id": target_person_id,
                    "target_display_name": target_display_name,
                    "l1_updated": l1_cnt,
                    "l2_updated": 1,
                    "l2_marked_recompress": 1,
                    "l3_updated": 1,
                    "kg_entities_updated": 1,
                    "kg_relations_updated": 1,
                }

        def _make_wav(marker: int, ms: int = 1200) -> bytes:
            n = int(16000 * ms / 1000)
            first = int(marker).to_bytes(2, "little", signed=True)
            rest = b"".join(
                (2200 if (i % 2 == 0) else -2200).to_bytes(2, "little", signed=True)
                for i in range(n - 1)
            )
            return pcm16_to_wav_bytes(first + rest)

        def _fake_extract(pcm: bytes) -> list[float]:
            if len(pcm) < 640:
                return []
            s0 = int.from_bytes(pcm[:2], "little", signed=True)
            if s0 == 1111:
                return [0.99, 0.05, 0.0, 0.0]  # Speaker A (will be promoted -> marta)
            if s0 == 2222:
                return [0.05, 0.99, 0.0, 0.0]  # Speaker B (stays unknown -> merged/deleted)
            return [0.0, 0.0, 1.0, 0.0]

        stt_text = {"val": "Alfred, włącz światło w salonie."}
        fast = MockSTTBackend("parakeet", lambda _p: (stt_text["val"], 0.92))
        transcriber = DualPassTranscriber(fast=fast, accurate=None, policy=DualPassPolicy(mode="never"))

        with tempfile.TemporaryDirectory() as td:
            vp_path = Path(td) / "profiles.json"
            gw_sid = SpeakerIdentifier(
                extractor=_fake_extract,
                threshold=0.60,
                min_margin=0.06,
                cluster_threshold=0.48,
                model_name="mock-cam++",
                profiles_path=vp_path,
            )
            admin_sid = SpeakerIdentifier(
                extractor=_fake_extract,
                threshold=0.60,
                min_margin=0.06,
                cluster_threshold=0.48,
                model_name="mock-cam++",
                profiles_path=vp_path,
            )
            gw = AudioGateway(
                sources=[],
                transcriber=transcriber,
                l1_stream=_MemStream(),
                speaker_identifier=gw_sid,
            )
            gw.start()
            gw_http = AudioGatewayHTTPServer(gw, host="127.0.0.1", port=0)
            gw_http.start()

            fake_pg = _RetroPG()
            fake_r = _FakeRedis()
            env_file = Path(td) / ".env"
            env_file.write_text("ALFRED_SPEAKER_THRESHOLD=0.60\nALFRED_CLUSTER_THRESHOLD=0.48\n", encoding="utf-8")

            ctx = AlfredAdminContext(
                pg=fake_pg,  # type: ignore[arg-type]
                env_path=env_file,
                docker=DockerUnixClient("/nonexistent/docker.sock"),
                gemini=_FakeGemini(),  # type: ignore[arg-type]
                bridges=_FakeBridges(),  # type: ignore[arg-type]
                speaker_identifier=admin_sid,
                audio_gateway_url=f"http://127.0.0.1:{gw_http.bound_port}",
                enable_embedder=False,
            )
            ctx.privacy_store._r = fake_r
            ctx.redis_l1._r = fake_r
            ctx.l1_stream = _MemStream()  # type: ignore[assignment]
            srv = create_server(ctx, host="127.0.0.1", port=0)
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            base = f"http://127.0.0.1:{srv.server_address[1]}"

            def _req(path: str, method: str = "GET", payload: dict | None = None):
                data = json.dumps(payload).encode("utf-8") if payload is not None else None
                req = urllib.request.Request(
                    f"{base}{path}",
                    data=data,
                    headers={"Content-Type": "application/json"} if data else {},
                    method=method,
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    return resp.status, resp.read()

            try:
                wav_a = _make_wav(1111, 1200)
                wav_b = _make_wav(2222, 1200)

                # 1. Unknown Speaker A tries wake word -> labeled Osoba#1, Resident-Only Wake MUST DENY!
                st, raw = _req(
                    "/api/audio/listen",
                    "POST",
                    {
                        "audio_b64": base64.b64encode(wav_a).decode("ascii"),
                        "speaker": "auto",
                        "zone": "salon",
                        "house_mode": "FAMILY",
                        "save_to_memory": True,
                    },
                )
                self.assertEqual(st, 200)
                r1 = json.loads(raw)
                self.assertEqual(r1["action"], "wake_denied")
                self.assertEqual(r1["speaker"], "speaker_1")
                self.assertEqual(r1["speaker_name"], "Osoba#1")
                self.assertEqual(r1["voice_access"], "none")
                self.assertTrue(r1["biometrics"]["is_unknown_cluster"])
                self.assertIn("Osoba#1", r1["deny_reason"])

                # 2. Unknown Speaker A speaks ambient phrase -> saved to L1 under speaker_1 + 2nd passive WAV
                stt_text["val"] = "Pamiętaj żeby jutro kupić mleko."
                st, raw = _req(
                    "/api/audio/listen",
                    "POST",
                    {
                        "audio_b64": base64.b64encode(wav_a).decode("ascii"),
                        "speaker": "auto",
                        "zone": "kuchnia",
                        "house_mode": "FAMILY",
                        "save_to_memory": True,
                    },
                )
                self.assertEqual(st, 200)
                r2 = json.loads(raw)
                self.assertEqual(r2["action"], "ambient_recorded")
                self.assertEqual(r2["speaker"], "speaker_1")
                self.assertEqual(r2["speaker_name"], "Osoba#1")
                self.assertEqual(r2["biometrics"]["cluster_samples"], 2)
                self.assertEqual(fake_pg.saved_l1[-1]["speaker"], "speaker_1")

                # 3. Unknown Speaker B speaks -> creates Osoba#2
                stt_text["val"] = "Dzień dobry wszystkim."
                st, raw = _req(
                    "/api/audio/listen",
                    "POST",
                    {
                        "audio_b64": base64.b64encode(wav_b).decode("ascii"),
                        "speaker": "auto",
                        "zone": "salon",
                        "house_mode": "FAMILY",
                        "save_to_memory": True,
                    },
                )
                self.assertEqual(st, 200)
                r3 = json.loads(raw)
                self.assertEqual(r3["speaker"], "speaker_2")
                self.assertEqual(r3["speaker_name"], "Osoba#2")

                # 4. GET /api/audio/biometrics/clusters returns both clusters with ZERO float vectors + playable WAV
                st, raw = _req("/api/audio/biometrics/clusters")
                self.assertEqual(st, 200)
                cls = json.loads(raw)["clusters"]
                self.assertEqual({c["cluster_id"] for c in cls}, {"speaker_1", "speaker_2"})
                c1 = next(c for c in cls if c["cluster_id"] == "speaker_1")
                self.assertNotIn("centroid", c1)
                self.assertEqual(c1["samples_count"], 2)
                st_wav, wav_data = _req(
                    f"/api/audio/biometrics/clusters/sample?cluster_id=speaker_1&sample_id={c1['samples'][0]['sample_id']}"
                )
                self.assertEqual(st_wav, 200)
                self.assertTrue(wav_data.startswith(b"RIFF"))

                # 5. Promote speaker_1 (Osoba#1) -> marta: transfers 2 passive WAVs, builds voiceprint, rewrites DB!
                st, raw = _req(
                    "/api/audio/biometrics/clusters/promote",
                    "POST",
                    {
                        "cluster_id": "speaker_1",
                        "person_id": "marta",
                        "add_voice_samples": True,
                        "retroactive": True,
                    },
                )
                self.assertEqual(st, 200)
                prom = json.loads(raw)
                self.assertTrue(prom["ok"])
                self.assertEqual(prom["person_id"], "marta")
                self.assertEqual(prom["display_name"], "Marta")
                self.assertEqual(prom["wav_samples_transferred"], 2)
                self.assertEqual(prom["voiceprint_samples_count"], 2)
                self.assertEqual(prom["retroactive"]["l1_updated"], 1)
                self.assertEqual(fake_pg.saved_l1[0]["speaker"], "marta")  # retroactively updated!
                self.assertEqual(prom["biometrics"]["unknown_clusters_count"], 1)  # only speaker_2 left

                # 6. Next wake command from Speaker A -> AudioGateway hot-reloads profiles.json -> Marta ALLOWED!
                stt_text["val"] = "Alfred, włącz światło w salonie."
                st, raw = _req(
                    "/api/audio/listen",
                    "POST",
                    {
                        "audio_b64": base64.b64encode(wav_a).decode("ascii"),
                        "speaker": "auto",
                        "zone": "salon",
                        "house_mode": "FAMILY",
                        "save_to_memory": False,
                    },
                )
                self.assertEqual(st, 200)
                r_after = json.loads(raw)
                self.assertEqual(r_after["action"], "command")
                self.assertEqual(r_after["speaker"], "marta")
                self.assertEqual(r_after["speaker_name"], "Marta")
                self.assertEqual(r_after["voice_access"], "full")
                self.assertTrue(r_after["biometrics"]["confident"])

                # 7. Update cluster_threshold via /api/audio/biometrics/config & delete remaining cluster
                st, raw = _req("/api/audio/biometrics/config", "POST", {"cluster_threshold": 0.52})
                self.assertEqual(st, 200)
                self.assertAlmostEqual(json.loads(raw)["biometrics"]["cluster_threshold"], 0.52, places=2)

                st, raw = _req("/api/audio/biometrics/clusters/delete", "POST", {"cluster_id": "speaker_2"})
                self.assertEqual(st, 200)
                self.assertEqual(json.loads(raw)["biometrics"]["unknown_clusters_count"], 0)
            finally:
                srv.shutdown()
                srv.server_close()
                gw_http.stop()
                gw.stop()

    @unittest.skipUnless(
        os.environ.get("ALFRED_RUN_LIVE_PG_TESTS") == "1" or Path("/.dockerenv").is_file(),
        "Live PostgreSQL retroactive speaker promotion test runs inside container or with ALFRED_RUN_LIVE_PG_TESTS=1",
    )
    def test_live_postgres_admin_promote_speaker_cluster_retroactive_and_no_prefix_collision(self) -> None:
        """Verify real PostgreSQL retroactive rewrite across L1, L2, L3, KG (entity merge + relations)
        AND confirm `speaker_1`/`Osoba#1` NEVER mangles `speaker_10`/`Osoba#10`!"""
        pg = PostgresStore()
        tag = f"CLPROM_{uuid.uuid4().hex[:6]}"
        sid1 = f"l2:test:{tag}_1"
        sid10 = f"l2:test:{tag}_10"
        l1_ids: list[int] = []
        l3_ids: list[int] = []
        ent_ids: list[int] = []
        try:
            u1 = pg.save_l1_utterance(zone="salon", speaker="speaker_1", text=f"Test speaker_1 {tag}", external_utterance_id=f"{tag}_u1")
            u10 = pg.save_l1_utterance(zone="salon", speaker="speaker_10", text=f"Test speaker_10 {tag}", external_utterance_id=f"{tag}_u10")
            assert u1 is not None and u10 is not None
            l1_ids.extend([u1, u10])

            pg.upsert_l2_state(
                session_id=sid1,
                zone="salon",
                state={
                    "participants": ["speaker_1", "przemek"],
                    "topic": f"Rozmowa z Osoba#1 o wakacjach {tag}",
                    "decisions": [f"Osoba#1 rezerwuje hotel {tag}"],
                    "tasks": [],
                    "open_questions": [],
                    "positions": [{"speaker": "speaker_1", "stance": "Osoba#1 woli góry"}],
                },
            )
            pg.link_l1_to_l2_session(sid1, external_utterance_ids=[f"{tag}_u1"])
            pg.upsert_l2_state(
                session_id=sid10,
                zone="salon",
                state={
                    "participants": ["speaker_10", "przemek"],
                    "topic": f"Rozmowa z Osoba#10 o rowerze {tag}",
                    "decisions": [f"Osoba#10 naprawia rower {tag}"],
                    "tasks": [],
                    "open_questions": [],
                    "positions": [],
                },
            )
            pg.link_l1_to_l2_session(sid10, external_utterance_ids=[f"{tag}_u10"])

            f1 = pg.save_l3_fact_candidate(
                scope="HOUSEHOLD",
                owner_id="speaker_1",
                category="preference",
                content=f"Osoba#1 lubi kawę bez mleka ({tag}).",
                source=f"voice:speaker_1:{tag}",
                confirmed=True,
            )
            f10 = pg.save_l3_fact_candidate(
                scope="HOUSEHOLD",
                owner_id="speaker_10",
                category="preference",
                content=f"Osoba#10 jeździ na rowerze ({tag}).",
                source=f"voice:speaker_10:{tag}",
                confirmed=True,
            )
            l3_ids.extend([f1, f10])

            e1 = pg.admin_kg_create_entity(kind="person", name="Osoba#1", aliases=[])
            ent_ids.append(e1["entity_id"])
            pg.admin_kg_create_relation(subject_name="Osoba#1", predicate=f"lubi_{tag}", object_name=f"Kawa_{tag}", confirmed=True)
            pg.admin_kg_create_relation(subject_name="Osoba#10", predicate=f"ma_{tag}", object_name=f"Rower_{tag}", confirmed=True)

            res = pg.admin_promote_speaker_cluster("speaker_1", "marta", "Marta", allow_vaults=True)
            self.assertEqual(res["l1_updated"], 1)
            self.assertGreaterEqual(res["l2_updated"], 1)
            self.assertEqual(res["l3_updated"], 1)
            self.assertGreaterEqual(res["kg_entities_updated"], 1)
            self.assertGreaterEqual(res["kg_relations_updated"], 1)

            with pg._tx() as cur:
                cur.execute("SELECT speaker FROM memory_l1 WHERE utterance_id = %s", (u1,))
                self.assertEqual(cur.fetchone()[0], "marta")
                cur.execute("SELECT speaker FROM memory_l1 WHERE utterance_id = %s", (u10,))
                self.assertEqual(cur.fetchone()[0], "speaker_10")  # NOT mangled!

                cur.execute("SELECT active_topic, participants, rolling_summary, needs_recompress FROM memory_l2 WHERE session_id = %s", (sid1,))
                r2 = cur.fetchone()
                self.assertIn("Marta", r2[0])
                self.assertIn("marta", r2[1])
                self.assertNotIn("speaker_1", r2[1])
                self.assertIn("Marta", r2[2])
                self.assertTrue(r2[3])

                cur.execute("SELECT active_topic, participants FROM memory_l2 WHERE session_id = %s", (sid10,))
                r2_10 = cur.fetchone()
                self.assertIn("Osoba#10", r2_10[0])
                self.assertIn("speaker_10", r2_10[1])

                cur.execute("SELECT owner_id, source, content FROM memory_l3 WHERE fact_id = %s", (f1,))
                r3 = cur.fetchone()
                self.assertEqual(r3[0], "marta")
                self.assertIn("marta", r3[1])
                self.assertIn("Marta lubi kawę", r3[2])

                cur.execute("SELECT owner_id, content FROM memory_l3 WHERE fact_id = %s", (f10,))
                r3_10 = cur.fetchone()
                self.assertEqual(r3_10[0], "speaker_10")
                self.assertIn("Osoba#10", r3_10[1])

                cur.execute("SELECT subject_name FROM kg_relations WHERE predicate = %s", (f"lubi_{tag}",))
                self.assertEqual(cur.fetchone()[0], "Marta")
                cur.execute("SELECT subject_name FROM kg_relations WHERE predicate = %s", (f"ma_{tag}",))
                self.assertEqual(cur.fetchone()[0], "Osoba#10")
        finally:
            with pg._tx() as cur:
                cur.execute("DELETE FROM kg_relations WHERE predicate IN (%s, %s)", (f"lubi_{tag}", f"ma_{tag}"))
                cur.execute("DELETE FROM kg_entities WHERE name = 'Osoba#1'")
                if l1_ids:
                    cur.execute("DELETE FROM memory_l1 WHERE utterance_id = ANY(%s)", (l1_ids,))
                if l3_ids:
                    cur.execute("DELETE FROM memory_l3 WHERE fact_id = ANY(%s)", (l3_ids,))
                cur.execute("DELETE FROM memory_l2 WHERE session_id = ANY(%s)", ([sid1, sid10],))

    def test_probe_llms_busy_props_fallback_and_stopped_qwen(self) -> None:
        """probe_llms must skip stopped qwen-flash, treat 503 no-slot-available as busy,
        and fall back to /props when /health times out during ik_llama.cpp prompt prefill."""
        import io
        import socket
        import types

        ctx = AlfredAdminContext.__new__(AlfredAdminContext)
        ctx.llm = types.SimpleNamespace(
            urls={"continuous": "http://bocian.test:8080", "night": "http://gemma.test:8080"},
            _ssl_context=lambda _u: None,
        )

        class _Resp:
            def __init__(self, status: int, payload: dict) -> None:
                self.status = status
                self._raw = json.dumps(payload).encode("utf-8")

            def read(self) -> bytes:
                return self._raw

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        seen_urls: list[str] = []

        def fake_urlopen(req, timeout=None, context=None):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            seen_urls.append(url)
            if url == "http://bocian.test:8080/health":
                return _Resp(200, {"status": "ok", "slots_idle": 2, "slots_processing": 0})
            if url == "http://gemma.test:8080/health":
                raise socket.timeout("timed out")
            if url == "http://gemma.test:8080/props":
                return _Resp(200, {"model_alias": "gemma-4-12b", "total_slots": 1})
            raise AssertionError(f"Unexpected probe URL: {url}")

        containers = [
            {"service": "bocian", "state": "running"},
            {"service": "gemma", "state": "running"},
            {"service": "qwen-flash", "state": "exited"},
        ]
        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = ctx.probe_llms(containers=containers)

        self.assertTrue(res["bocian"]["ok"])
        self.assertFalse(res["bocian"]["busy"])
        self.assertTrue(res["gemma"]["ok"])
        self.assertTrue(res["gemma"]["busy"])
        self.assertEqual(res["gemma"]["status"], "processing")
        self.assertEqual(res["gemma"]["slots_processing"], 1)
        self.assertFalse(res["qwen-flash"]["ok"])
        self.assertEqual(res["qwen-flash"]["status"], "stopped")
        self.assertFalse(any("qwen" in u for u in seen_urls))

        # Also verify HTTP 503 "no slot available" and "loading model" handling
        def fake_urlopen_503(req, timeout=None, context=None):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if url == "http://bocian.test:8080/health":
                raise urllib.error.HTTPError(
                    url,
                    503,
                    "Service Unavailable",
                    {},
                    io.BytesIO(json.dumps({"status": "loading model"}).encode("utf-8")),
                )
            if url == "http://gemma.test:8080/health":
                raise urllib.error.HTTPError(
                    url,
                    503,
                    "Service Unavailable",
                    {},
                    io.BytesIO(json.dumps({"status": "no slot available", "slots_idle": 0, "slots_processing": 1}).encode("utf-8")),
                )
            raise AssertionError(f"Unexpected URL: {url}")

        with patch("urllib.request.urlopen", side_effect=fake_urlopen_503):
            res2 = ctx.probe_llms(containers=containers)

        self.assertFalse(res2["bocian"]["ok"])
        self.assertTrue(res2["bocian"].get("loading"))
        self.assertTrue(res2["gemma"]["ok"])
        self.assertTrue(res2["gemma"]["busy"])


if __name__ == "__main__":
    unittest.main()
