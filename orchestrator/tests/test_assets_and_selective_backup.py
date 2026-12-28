"""Unit tests for persistent LocalAssetStore and Selective Single-Archive Backup & Restore."""

from __future__ import annotations

import datetime as dt
import io
import json
import os
import stat
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

from orchestrator.asset_store import LOCAL_URI_PREFIX, LocalAssetStore
from orchestrator.backup_manager import (
    BACKUP_ARCHIVE_SCHEMA,
    cli_main,
    create_backup_archive,
    delete_host_archive,
    inspect_backup_archive,
    list_host_archives,
    normalize_components,
    restore_backup_archive,
)
from orchestrator.message_bridges import MatrixReadOnlyIngestor, import_messenger_export
from orchestrator.persons import default_household_registry
from orchestrator.signal_worker import SignalChatWorker


# Minimal valid 1x1 PNG bytes
_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)


class _FakeBackupTransport:
    """In-memory mock of DockerBackupTransport for zero-Docker unit testing."""

    def __init__(self) -> None:
        self.tables = {
            "router_training_examples",
            "router_training_queue",
            "calendar_accounts",
            "calendar_sources",
            "bridge_health",
            "chat_scope_overrides",
            "ignored_chats",
            "persons",
            "memory_l1",
            "memory_l2",
            "memory_l3",
            "memory_l3_sources",
            "kg_entities",
            "kg_relations",
            "kg_entity_links",
            "kg_duplicate_ignores",
            "kb_jobs",
            "messages_archive",
            "message_digests",
            "sentiment_records",
            "sentiment_threads",
            "sentiment_reports",
            "sentiment_training_examples",
            "proactive_reminders",
            "notifications",
            "actions_log",
            "egress_log",
            "vault_access_log",
        }
        self.databases = {"alfred", "synapse", "mautrix_whatsapp", "mautrix_meta"}
        self.volumes = {
            "alfred_signal_cli_config",
            "alfred_synapse_data",
            "alfred_mautrix_whatsapp_data",
            "alfred_mautrix_meta_data",
            "alfred_bridge_registrations",
        }
        self.dumped_tables: list[tuple[str, ...]] = []
        self.dumped_dbs: list[str] = []
        self.archived_volumes: list[tuple[str, tuple[str, ...]]] = []
        self.executed_sql: list[tuple[str, str]] = []
        self.restored_volumes: list[tuple[str, bool, int]] = []
        self.stopped_services: list[str] = []
        self.started_services: list[str] = []

    def available(self) -> bool:
        return True

    def list_existing_tables(self, database: str | None = None) -> set[str]:
        return set(self.tables)

    def list_existing_databases(self) -> set[str]:
        return set(self.databases)

    def list_existing_volumes(self) -> set[str]:
        return set(self.volumes)

    def dump_pg_tables(self, tables: Any, *, database: str | None = None) -> bytes:
        t_tuple = tuple(tables)
        self.dumped_tables.append(t_tuple)
        lines = [f"-- dump tables: {','.join(t_tuple)}"]
        for t in t_tuple:
            lines.append(f"INSERT INTO public.{t} (id) VALUES (1) ON CONFLICT DO NOTHING;")
        return ("\n".join(lines) + "\n").encode("utf-8")

    def dump_pg_database(self, database: str) -> bytes:
        self.dumped_dbs.append(database)
        return f"-- bridge db dump: {database}\nSELECT 1;\n".encode("utf-8")

    def execute_pg_sql(self, sql_bytes: bytes, *, database: str | None = None) -> None:
        self.executed_sql.append((database or "alfred", sql_bytes.decode("utf-8")))

    def archive_volume_bytes(self, volume_name: str, *, excludes: Any = ()) -> bytes:
        self.archived_volumes.append((volume_name, tuple(excludes)))
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tf:
            payload = f"vol:{volume_name}".encode("utf-8")
            ti = tarfile.TarInfo(name="marker.txt")
            ti.size = len(payload)
            tf.addfile(ti, io.BytesIO(payload))
        return buf.getvalue()

    def restore_volume_bytes(self, volume_name: str, tar_bytes: bytes, *, replace: bool = True) -> None:
        self.restored_volumes.append((volume_name, replace, len(tar_bytes)))

    def stop_service(self, service: str) -> None:
        self.stopped_services.append(service)

    def start_service(self, service: str) -> None:
        self.started_services.append(service)


class TestLocalAssetStore(unittest.TestCase):
    def test_save_lookup_receipt_metadata_and_path_traversal_guard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = LocalAssetStore(Path(td) / "assets")

            # 1. Chat photo saved by deterministic source_ref (mxc://)
            saved = store.save_bytes(
                _TINY_PNG,
                category="chats",
                mime="image/png",
                source_ref="mxc://alfred.local/photo123",
                metadata={"platform": "whatsapp", "msg_id": 42},
            )
            self.assertTrue(saved.local_uri.startswith(f"{LOCAL_URI_PREFIX}chats/"))
            self.assertTrue(saved.abs_path.is_file())

            # O(1) lookup by mxc:// returns the exact same on-disk asset
            found = store.find_by_source("mxc://alfred.local/photo123")
            self.assertIsNotNone(found)
            assert found is not None
            self.assertEqual(found.local_uri, saved.local_uri)
            self.assertEqual(store.read_local_uri(saved.local_uri), (_TINY_PNG, "image/png"))

            # 2. Receipt photo + OCR metadata update + list_receipts
            rec = store.save_bytes(
                _TINY_PNG,
                category="receipts",
                mime="image/png",
                source_ref="signal:att_receipt_99",
                occurred_at=dt.datetime(2026, 12, 28, 10, 0, tzinfo=dt.timezone.utc),
            )
            self.assertIn("receipts/2026/12/", rec.rel_path)
            self.assertTrue(store.update_metadata(rec.local_uri, {"receipt": {"store": "Biedronka", "total": "45.90"}}))
            found_rec = store.find_by_source("signal:att_receipt_99", categories=("receipts",))
            self.assertIsNotNone(found_rec)
            assert found_rec is not None
            self.assertEqual(found_rec.local_uri, rec.local_uri)
            self.assertEqual((found_rec.metadata or {}).get("receipt", {}).get("store"), "Biedronka")
            receipts = store.list_receipts(limit=5)
            self.assertEqual(len(receipts), 1)
            self.assertEqual(receipts[0]["extra"]["receipt"]["total"], "45.90")

            # 3. Path traversal is strictly rejected
            self.assertIsNone(store.resolve_asset("local://../../etc/passwd"))
            self.assertIsNone(store.resolve_asset("local:///etc/passwd"))
            self.assertIsNone(store.resolve_asset("mxc://not-local/x"))

            # 4. Summary counts match
            summ = store.summary()
            self.assertEqual(summ["total_files"], 2)
            self.assertEqual(summ["categories"]["chats"]["files"], 1)
            self.assertEqual(summ["categories"]["receipts"]["files"], 1)


class TestBridgesAndSignalAssetCaching(unittest.TestCase):
    def test_matrix_ingestor_caches_images_and_voice_notes_once(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            astore = LocalAssetStore(Path(td) / "assets")
            dl_img_calls: list[str] = []
            dl_voice_calls: list[str] = []

            class _FakeMatrixClient:
                def download_mxc_media(self, mxc_url: str, *, token: str, thumbnail: bool = False, **kw: Any) -> tuple[bytes, str]:
                    dl_img_calls.append(mxc_url)
                    return _TINY_PNG, "image/png"

                def download_mxc(self, mxc_url: str, *, token: str) -> bytes:
                    dl_voice_calls.append(mxc_url)
                    return b"OggS-fake-voice-bytes"

            class _FakeStore:
                def __init__(self) -> None:
                    self.rows: list[dict[str, Any]] = []

                def save_archived_message(self, **kw: Any) -> int:
                    self.rows.append(kw)
                    return len(self.rows)

                def save_message_digest(self, **kw: Any) -> int:
                    return 1

            fake_stt = MagicMock()
            fake_stt.transcribe.return_value = MagicMock(text="Kup mleko", confidence=0.95, is_hallucination=False)

            ing = MatrixReadOnlyIngestor(
                client=_FakeMatrixClient(),  # type: ignore[arg-type]
                accounts=[("przemek", "tok1")],
                store=_FakeStore(),
                stt_backend=fake_stt,
                audio_decoder=lambda b: b"\x00\x01" * 1000,
                asset_store=astore,
            )

            # Image downloaded ONCE even when called twice for the same mxc://
            ing._ensure_local_image_asset("mxc://alfred.local/img_once", token="tok1", media_mime="image/png")
            ing._ensure_local_image_asset("mxc://alfred.local/img_once", token="tok1", media_mime="image/png")
            self.assertEqual(len(dl_img_calls), 1)
            self.assertEqual(ing.stats["assets_saved_local"], 1)
            self.assertEqual(ing.stats["assets_cache_hits"], 1)
            self.assertIsNotNone(astore.find_by_source("mxc://alfred.local/img_once"))

            # Voice note downloaded ONCE and cached under voice/
            txt1, _ = ing._transcribe_voice_note("mxc://alfred.local/voice_once", token="tok1")
            txt2, _ = ing._transcribe_voice_note("mxc://alfred.local/voice_once", token="tok1")
            self.assertEqual(txt1, "Kup mleko")
            self.assertEqual(txt2, "Kup mleko")
            self.assertEqual(len(dl_voice_calls), 1)
            self.assertIsNotNone(astore.find_by_source("mxc://alfred.local/voice_once", categories=("voice",)))

    def test_messenger_zip_import_persists_photos_locally(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            astore = LocalAssetStore(Path(td) / "assets")
            zbuf = io.BytesIO()
            msg_json = {
                "participants": [{"name": "Przemek"}, {"name": "Marta"}],
                "title": "Marta",
                "messages": [
                    {
                        "sender_name": "Marta",
                        "timestamp_ms": 1798200000000,
                        "content": "Zobacz zdjęcie",
                        "photos": [{"uri": "messages/inbox/marta_1/photos/pic1.png"}],
                    }
                ],
            }
            with zipfile.ZipFile(zbuf, "w") as zf:
                zf.writestr("messages/inbox/marta_1/message_1.json", json.dumps(msg_json))
                zf.writestr("messages/inbox/marta_1/photos/pic1.png", _TINY_PNG)

            saved_rows: list[dict[str, Any]] = []

            class _MemStore:
                def save_archived_message(self, **kw: Any) -> int:
                    saved_rows.append(kw)
                    return len(saved_rows)

                def save_message_digest(self, **kw: Any) -> int:
                    return 1

            res = import_messenger_export(
                raw_bytes=zbuf.getvalue(),
                filename="messenger.zip",
                store=_MemStore(),
                asset_store=astore,
            )
            self.assertEqual(res["saved_new"], 1)
            self.assertEqual(len(saved_rows), 1)
            murl = str(saved_rows[0].get("media_url") or "")
            self.assertTrue(murl.startswith("local://chats/"), f"Expected local://chats/ URI, got {murl!r}")
            self.assertEqual(astore.read_local_uri(murl), (_TINY_PNG, "image/png"))

    def test_signal_worker_persists_receipt_once_and_links_local_uri(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            astore = LocalAssetStore(Path(td) / "assets")
            dl_calls: list[str] = []

            sig = MagicMock()
            sig.sender_number = "+48665763670"
            sig.account_aci = ""
            sig.ensure_sender_number.return_value = "+48665763670"

            def _dl(att_id: str) -> bytes:
                dl_calls.append(att_id)
                return _TINY_PNG

            sig.download_attachment.side_effect = _dl
            sig.send_message.return_value = {"timestamp": 1798300009999}

            fake_llm = MagicMock()
            fake_llm.run_skill.return_value = {
                "store": "Lidl",
                "total": "89.50",
                "currency": "PLN",
                "date": "2026-12-28",
                "items": [{"name": "Chleb", "price": "6.50"}],
            }
            turn_handler = MagicMock()
            turn_handler.local_llm = fake_llm
            turn_handler.gemini = None

            archived: list[dict[str, Any]] = []
            pg = MagicMock()
            pg.save_archived_message.side_effect = lambda **kw: archived.append(kw) or len(archived)
            pg.is_chat_ignored.return_value = False
            pg.get_chat_scope_override.return_value = None
            pg.load_resident_bridge_identifiers.return_value = None

            worker = SignalChatWorker(
                signal_connector=sig,
                turn_handler=turn_handler,
                retriever=MagicMock(),
                pg=pg,
                redis_client=None,
                person_registry_provider=default_household_registry,
                asset_store=astore,
            )

            now_ms = int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)
            out = worker.handle_message(
                {
                    "source": "+48665763670",
                    "destination": "+48665763670",
                    "is_note_to_self": True,
                    "is_sync_sent": True,
                    "timestamp": now_ms,
                    "text": "",
                    "attachments": [{"id": "sig_att_42", "contentType": "image/png", "filename": "paragon.png"}],
                }
            )
            self.assertEqual(out["action"], "replied_receipt")
            self.assertEqual(dl_calls, ["sig_att_42"])
            self.assertEqual(len(archived), 1)
            self.assertTrue(str(archived[0]["media_url"]).startswith("local://receipts/"))

            # Calling download helper a second time MUST hit disk cache (0 additional Signal downloads!)
            raw2, stored2 = worker._download_or_load_attachment(
                {"id": "sig_att_42", "contentType": "image/png"},
                category="receipts",
                default_mime="image/png",
            )
            self.assertEqual(raw2, _TINY_PNG)
            self.assertIsNotNone(stored2)
            self.assertEqual(dl_calls, ["sig_att_42"])
            receipts = astore.list_receipts(limit=5)
            self.assertEqual(len(receipts), 1)
            self.assertEqual(receipts[0]["extra"]["receipt"]["store"], "Lidl")


class TestAdminMediaLocalCacheAndVaultGuard(unittest.TestCase):
    def test_fetch_archived_media_caches_once_and_respects_vault(self) -> None:
        from orchestrator.admin_server import AlfredAdminContext

        with tempfile.TemporaryDirectory() as td:
            astore = LocalAssetStore(Path(td) / "assets")
            dl_calls: list[str] = []

            class _FakePG:
                def __init__(self) -> None:
                    self.rows = {
                        10: {
                            "msg_id": 10,
                            "platform": "whatsapp",
                            "owner_user_id": "przemek",
                            "scope": "HOUSEHOLD",
                            "flags": [],
                            "kind": "image",
                            "media_url": "mxc://alfred.local/cached_once",
                            "media_mime": "image/png",
                            "chat_name": "Dom",
                            "sender_name": "Marta",
                            "content": "[Zdjęcie]",
                        },
                        11: {
                            "msg_id": 11,
                            "platform": "whatsapp",
                            "owner_user_id": "przemek",
                            "scope": "PRIVATE:przemek",
                            "flags": [],
                            "kind": "image",
                            "media_url": "mxc://alfred.local/cached_once",
                            "media_mime": "image/png",
                            "chat_name": "Sejf",
                            "sender_name": "Przemek",
                            "content": "[Zdjęcie]",
                        },
                    }

                def get_archived_message_media(self, msg_id: int, *, include_vaults: bool = False) -> dict[str, Any] | None:
                    row = self.rows.get(msg_id)
                    if row is None:
                        return None
                    if not include_vaults and row["scope"].startswith("PRIVATE:"):
                        raise PermissionError("Vault blocked")
                    return row

                def load_router_examples(self) -> list[Any]:
                    return []

            ctx = AlfredAdminContext.__new__(AlfredAdminContext)
            ctx.pg = _FakePG()  # type: ignore[assignment]
            ctx.debug_mode = False
            ctx.asset_store = astore
            ctx.matrix_ro_client = MagicMock()

            def _dl_mxc(url: str, **kw: Any) -> tuple[bytes, str]:
                dl_calls.append(url)
                return _TINY_PNG, "image/png"

            ctx.matrix_ro_client.download_mxc_media.side_effect = _dl_mxc

            old_acc = os.environ.get("MATRIX_SYNC_ACCOUNTS")
            os.environ["MATRIX_SYNC_ACCOUNTS"] = "przemek:tok_test"
            try:
                # 1st fetch hits Synapse once and persists locally
                b1, m1 = ctx.fetch_archived_message_media(10, thumbnail=False)
                self.assertEqual(b1, _TINY_PNG)
                self.assertEqual(m1, "image/png")
                self.assertEqual(len(dl_calls), 1)

                # 2nd fetch works even if Synapse client is completely gone!
                ctx.matrix_ro_client = None
                b2, m2 = ctx.fetch_archived_message_media(10, thumbnail=False)
                self.assertEqual(b2, _TINY_PNG)
                self.assertEqual(m2, "image/png")
                self.assertEqual(len(dl_calls), 1)

                # Vault guard STILL blocks PRIVATE:przemek when debug_mode=False, even though file is on disk!
                with self.assertRaises(PermissionError):
                    ctx.fetch_archived_message_media(11, thumbnail=False)
            finally:
                if old_acc is None:
                    os.environ.pop("MATRIX_SYNC_ACCOUNTS", None)
                else:
                    os.environ["MATRIX_SYNC_ACCOUNTS"] = old_acc


class TestSelectiveSingleArchiveBackup(unittest.TestCase):
    def test_selective_create_verify_tamper_detect_and_restore(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            backups_dir = root / "backups"
            assets_dir = root / "assets"
            vp_dir = root / "voiceprints"
            env_file = root / ".env"

            # Seed sample env (with both safe key and secret key)
            env_file.write_text(
                "ALFRED_TTS_ENGINE=wilga\nALFRED_TTS_SPEED=1.15\nGEMINI_API_KEY=SUPER_SECRET_123\n",
                encoding="utf-8",
            )
            # Seed sample local asset + regenerable thumb
            astore = LocalAssetStore(assets_dir)
            saved_img = astore.save_bytes(_TINY_PNG, category="chats", mime="image/png", source_ref="mxc://a/b")
            (assets_dir / "thumbs" / "aa").mkdir(parents=True, exist_ok=True)
            (assets_dir / "thumbs" / "aa" / "skip.jpg").write_bytes(b"thumbdata")
            # Seed sample voiceprints
            vp_dir.mkdir(parents=True, exist_ok=True)
            (vp_dir / "profiles.json").write_text('{"profiles":{"przemek":[0.1,0.2]}}', encoding="utf-8")

            tr = _FakeBackupTransport()

            # 1. Create selective archive WITHOUT secrets & WITHOUT bridge state
            res = create_backup_archive(
                components=["config", "persons", "memory_l3", "biometrics", "assets"],
                backups_dir=backups_dir,
                tag="test-sel",
                include_secrets=False,
                include_bridge_state=False,
                include_thumbs=False,
                env_file=env_file,
                assets_dir=assets_dir,
                voiceprints_dir=vp_dir,
                transport=tr,
            )
            self.assertTrue(res["ok"])
            arch_path = Path(res["path"])
            self.assertTrue(arch_path.is_file())
            self.assertEqual(stat.S_IMODE(arch_path.stat().st_mode), 0o600)
            self.assertEqual(res["components"], ["config", "persons", "memory_l3", "biometrics", "assets"])
            self.assertFalse(res["includes_secrets"])

            # Verify archive contains ONLY selected components, no env_full.env, no thumbs/
            with tarfile.open(arch_path, "r:gz") as tf:
                names = set(tf.getnames())
                self.assertIn("manifest.json", names)
                self.assertIn("config/env_safe.json", names)
                self.assertNotIn("config/env_full.env", names)
                self.assertIn("db/persons.sql", names)
                self.assertIn("db/memory_l3.sql", names)
                self.assertNotIn("db/memory_l1.sql", names)
                self.assertNotIn("db/messages.sql", names)
                self.assertIn("files/voiceprints/profiles.json", names)
                self.assertTrue(any(n.startswith("files/assets/chats/") for n in names))
                self.assertFalse(any("thumbs/" in n for n in names))
                safe_env = json.loads(tf.extractfile("config/env_safe.json").read().decode("utf-8"))  # type: ignore[union-attr]
                self.assertEqual(safe_env["ALFRED_TTS_ENGINE"], "wilga")
                self.assertNotIn("GEMINI_API_KEY", safe_env)

            # 2. Inspect + SHA-256 verification succeeds
            insp = inspect_backup_archive(arch_path, verify_checksums=True)
            self.assertTrue(insp["ok"])
            self.assertEqual(insp["manifest"]["schema"], BACKUP_ARCHIVE_SCHEMA)
            self.assertEqual(insp["checksum_errors"], [])

            # 3. list_host_archives finds it
            listed = list_host_archives(backups_dir)
            self.assertEqual(len(listed), 1)
            self.assertEqual(listed[0]["filename"], arch_path.name)
            self.assertEqual(listed[0]["tag"], "test-sel")

            # 4. Selective restore DRY-RUN modifies nothing
            restore_assets = root / "restored_assets"
            restore_vp = root / "restored_vp"
            restore_env = root / "restored.env"
            restore_env.write_text("ALFRED_TTS_ENGINE=piper\nGEMINI_API_KEY=KEEP_MY_KEY\n", encoding="utf-8")

            dry = restore_backup_archive(
                arch_path,
                components=["config", "assets"],
                mode="merge",
                dry_run=True,
                env_file=restore_env,
                assets_dir=restore_assets,
                voiceprints_dir=restore_vp,
                transport=tr,
            )
            self.assertTrue(dry["dry_run"])
            self.assertEqual(dry["components"], ["config", "assets"])
            self.assertFalse(restore_assets.exists())
            self.assertEqual(tr.executed_sql, [])

            # 5. Selective restore APPLY (`config` + `assets` merge, `memory_l3` replace)
            applied = restore_backup_archive(
                arch_path,
                components=["config", "memory_l3", "assets"],
                mode="replace",
                dry_run=False,
                include_secrets=False,
                env_file=restore_env,
                assets_dir=restore_assets,
                voiceprints_dir=restore_vp,
                transport=tr,
            )
            self.assertFalse(applied["dry_run"])
            # Safe env keys restored while existing secret GEMINI_API_KEY stayed untouched!
            rest_env_txt = restore_env.read_text(encoding="utf-8")
            self.assertIn("ALFRED_TTS_ENGINE=wilga", rest_env_txt)
            self.assertIn("GEMINI_API_KEY=KEEP_MY_KEY", rest_env_txt)
            # Assets restored to disk, voiceprints NOT touched because biometrics wasn't selected!
            self.assertEqual(LocalAssetStore(restore_assets).read_local_uri(saved_img.local_uri), (_TINY_PNG, "image/png"))
            self.assertFalse(restore_vp.exists())
            # SQL replace used DELETE ONLY on selected tables (never TRUNCATE CASCADE, never unselected tables)
            all_sql = "\n".join(s for _, s in tr.executed_sql)
            self.assertIn("SET session_replication_role = replica;", all_sql)
            self.assertIn("DELETE FROM public.memory_l3;", all_sql)
            self.assertNotIn("TRUNCATE", all_sql)
            self.assertNotIn("DELETE FROM public.persons;", all_sql)

            # 6. Tamper detection: corrupt a file in archive -> inspect_backup_archive fails SHA-256!
            tampered = root / "tampered.tar.gz"
            with tarfile.open(arch_path, "r:gz") as src_tf, tarfile.open(tampered, "w:gz") as dst_tf:
                for m in src_tf.getmembers():
                    raw = src_tf.extractfile(m).read() if m.isfile() else b""  # type: ignore[union-attr]
                    if m.name == "db/persons.sql":
                        raw = raw + b"-- TAMPERED\n"
                        m.size = len(raw)
                    dst_tf.addfile(m, io.BytesIO(raw))
            bad_insp = inspect_backup_archive(tampered, verify_checksums=True)
            self.assertFalse(bad_insp["ok"])
            self.assertTrue(any("db/persons.sql" in e for e in bad_insp["checksum_errors"]))

            # 7. Delete archive cleanly
            del_r = delete_host_archive(arch_path.name, backups_dir=backups_dir)
            self.assertTrue(del_r["ok"])
            self.assertEqual(list_host_archives(backups_dir), [])

    def test_integrations_backup_excludes_synapse_media_store_and_restores_bridges(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tr = _FakeBackupTransport()
            env_file = root / ".env"
            env_file.write_text("ALFRED_TTS_ENGINE=wilga\nGEMINI_API_KEY=SECRET_XYZ\n", encoding="utf-8")

            res = create_backup_archive(
                components=["config", "integrations"],
                backups_dir=root / "backups",
                include_secrets=True,
                include_bridge_state=True,
                env_file=env_file,
                transport=tr,
            )
            self.assertTrue(res["includes_secrets"])
            self.assertEqual(tr.dumped_dbs, ["synapse", "mautrix_whatsapp", "mautrix_meta"])
            syn_call = [ex for vn, ex in tr.archived_volumes if vn == "alfred_synapse_data"]
            self.assertEqual(len(syn_call), 1)
            self.assertIn("./media_store", syn_call[0])

            # Restore integrations stops & restarts bridge containers and restores bridge DBs + volumes
            rest = restore_backup_archive(
                res["path"],
                components=["integrations"],
                mode="replace",
                dry_run=False,
                restore_bridge_state=True,
                env_file=env_file,
                transport=tr,
            )
            self.assertTrue(rest["ok"])
            self.assertEqual(tr.stopped_services, ["mautrix-whatsapp", "mautrix-meta", "matrix-synapse", "signal-api"])
            self.assertEqual(tr.started_services, ["signal-api", "matrix-synapse", "mautrix-meta", "mautrix-whatsapp"])
            self.assertEqual(len(tr.restored_volumes), 5)

    def test_normalize_components_presets_and_cli_smoke(self) -> None:
        self.assertEqual(normalize_components(preset="config_and_integrations"), ["config", "integrations", "persons"])
        self.assertEqual(normalize_components(["assets,persons", "config"]), ["config", "persons", "assets"])
        self.assertNotIn("assets", normalize_components(preset="full", exclude=["assets", "audit"]))
        with self.assertRaises(ValueError):
            normalize_components(["nonexistent_comp"])

        with tempfile.TemporaryDirectory() as td:
            rc_list = cli_main(["list", "--backups-dir", td, "--json"])
            self.assertEqual(rc_list, 0)

    def test_admin_ui_and_cli_script_wiring(self) -> None:
        repo = Path(__file__).resolve().parent.parent.parent
        html = (repo / "orchestrator" / "admin_static" / "index.html").read_text(encoding="utf-8")
        ext_js = (repo / "orchestrator" / "admin_static" / "extensions.js").read_text(encoding="utf-8")
        list_js = (repo / "orchestrator" / "admin_static" / "list_kit.js").read_text(encoding="utf-8")
        cli_sh = repo / "deploy" / "alfred-vm" / "tools" / "alfred_backup.sh"

        for token in (
            "backup-components-grid",
            "backup-archives-tbody",
            "btn-bk-create-archive",
            "btn-assets-sync-200",
            "bk-cli-preview",
            "bk-upload-archive-file",
        ):
            self.assertIn(token, html)
            self.assertIn(token, ext_js)
        self.assertIn("backup-archives-tbody", list_js)
        self.assertTrue(cli_sh.is_file())
        self.assertTrue(os.access(cli_sh, os.X_OK))


if __name__ == "__main__":
    unittest.main()
