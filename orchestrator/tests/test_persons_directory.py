"""Unit & Live tests for Alfred Persons Directory: phone mapping (WhatsApp/Signal),
Messenger ID/name mapping, bridge contact discovery, and retroactive message remapping."""

from __future__ import annotations

import os
import unittest

from orchestrator.message_bridges import resolve_chat_scope
from orchestrator.persons import (
    PersonProfile,
    PersonRegistry,
    default_household_registry,
    normalize_messenger_id,
    normalize_phone,
    normalize_whatsapp_id,
)
from orchestrator.storage import PostgresStore

LIVE = os.environ.get("ALFRED_LIVE_TESTS") == "1"


class TestPersonsDirectoryUnit(unittest.TestCase):
    def test_phone_messenger_and_whatsapp_normalization(self) -> None:
        self.assertEqual(normalize_phone("+48 665-763-670"), "+48665763670")
        self.assertEqual(normalize_phone("0048 517 459 221"), "+48517459221")
        self.assertEqual(normalize_phone("601 234 567"), "+48601234567")
        self.assertEqual(normalize_phone("not-a-phone"), "")

        self.assertEqual(normalize_messenger_id("@facebook_1000123456789:alfred.local"), "1000123456789")
        self.assertEqual(normalize_messenger_id("https://www.messenger.com/t/jan.kowalski/"), "jan.kowalski")
        self.assertEqual(normalize_messenger_id("https://m.me/1000999888"), "1000999888")

        self.assertEqual(normalize_whatsapp_id("@whatsapp_lid-252969345892513:alfred.local"), "lid-252969345892513")
        self.assertEqual(normalize_whatsapp_id("48665763670@s.whatsapp.net"), "48665763670")

    def test_contact_resolution_whatsapp_signal_messenger_and_ambiguity_guard(self) -> None:
        reg = default_household_registry()
        reg.add(
            PersonProfile(
                person_id="babcia_basia",
                display_name="Babcia Basia",
                voice_access="basic",
                relation="rodzina",
                grammatical_gender="f",
                name_forms={"D": "Babci Basi"},
                phone_number="600 111 222",
                messenger_ids=("@facebook_1000999888777:alfred.local",),
                messenger_names=("Barbara Nowak",),
                aliases=("Mama Marty",),
            )
        )
        # Ambiguous first-name pair (must NOT falsely guess without phone/ID!)
        reg.add(
            PersonProfile(
                person_id="kasia_1", display_name="Kasia", voice_access="none",
                relation="znajomy", grammatical_gender="f", name_forms={},
                phone_number="+48601000001",
            )
        )
        reg.add(
            PersonProfile(
                person_id="kasia_2", display_name="Kasia", voice_access="none",
                relation="znajomy", grammatical_gender="f", name_forms={},
                phone_number="+48601000002",
            )
        )

        # 1. WhatsApp via whatsmeow_lid_map (LID -> phone -> Marta)
        lid_map = {"lid-252969345892513": "48517459221", "252969345892513": "48517459221"}
        p_marta = reg.resolve_contact(
            platform="whatsapp",
            sender_id="@whatsapp_lid-252969345892513:alfred.local",
            sender_name="Nieznany (WA)",
            lid_to_phone=lid_map,
        )
        self.assertIsNotNone(p_marta)
        assert p_marta is not None
        self.assertEqual(p_marta.person_id, "marta")

        # 2. WhatsApp via raw phone inside sender_name (`+48665763670 (WA)` -> Przemek)
        p_prz = reg.resolve_contact(platform="whatsapp", sender_name="+48665763670 (WA)")
        self.assertIsNotNone(p_prz)
        assert p_prz is not None
        self.assertEqual(p_prz.person_id, "przemek")

        # 3. Signal via 9-digit / E.164 phone -> Babcia Basia
        p_sig = reg.resolve_contact(platform="signal", sender_id="+48600111222")
        self.assertIsNotNone(p_sig)
        assert p_sig is not None
        self.assertEqual(p_sig.person_id, "babcia_basia")

        # 4. Messenger via Facebook numeric ID & via Messenger display name (with `(FB)` suffix)
        p_fb1 = reg.resolve_contact(platform="messenger", sender_id="@facebook_1000999888777:alfred.local", sender_name="FB User")
        self.assertEqual(p_fb1.person_id if p_fb1 else None, "babcia_basia")
        p_fb2 = reg.resolve_contact(platform="messenger", sender_name="Barbara Nowak (FB)")
        self.assertEqual(p_fb2.person_id if p_fb2 else None, "babcia_basia")

        # 5. Ambiguous name "Kasia (WA)" without phone MUST return None (no false conflation!)
        self.assertIsNone(reg.resolve_contact(platform="whatsapp", sender_name="Kasia (WA)"))
        # With phone it resolves unambiguously!
        p_k2 = reg.resolve_contact(platform="whatsapp", sender_name="Kasia (WA)", phone="+48601000002")
        self.assertEqual(p_k2.person_id if p_k2 else None, "kasia_2")

    def test_messenger_spouse_mapping_promotes_shared_chat_to_household(self) -> None:
        res_ids = {
            "przemek": {"@przemek:", "48665763670", "665763670"},
            "marta": {"@marta:", "48517459221", "517459221", "1000555444333", "facebook_1000555444333", "marta świercz"},
        }
        # 1:1 Messenger chat between Przemek & Marta matched by Facebook ID -> HOUSEHOLD!
        sc_fb = resolve_chat_scope(
            owner_user_id="przemek",
            member_ids=["@przemek:alfred.local", "@facebook_1000555444333:alfred.local"],
            chat_name="Marta Świercz (FB)",
            is_group=False,
            resident_identifiers=res_ids,
        )
        self.assertEqual(sc_fb, "HOUSEHOLD")

        # 1:1 Messenger chat matched by Messenger name alone -> HOUSEHOLD!
        sc_name = resolve_chat_scope(
            owner_user_id="przemek",
            member_ids=["@przemek:alfred.local", "@facebook_unknown:alfred.local"],
            chat_name="Marta Świercz (FB)",
            is_group=False,
            resident_identifiers=res_ids,
        )
        self.assertEqual(sc_name, "HOUSEHOLD")

        # 1:1 Messenger chat with coworker -> PRIVATE:przemek!
        sc_coworker = resolve_chat_scope(
            owner_user_id="przemek",
            member_ids=["@przemek:alfred.local", "@facebook_999000111:alfred.local"],
            chat_name="Marek z pracy (FB)",
            is_group=False,
            resident_identifiers=res_ids,
        )
        self.assertEqual(sc_coworker, "PRIVATE:przemek")

    def test_replace_known_phones_in_text_json_and_participants(self) -> None:
        reg = default_household_registry()
        # Multiple phone formats -> display_name; unknown phones, dates & times untouched!
        txt = "Dnia 2026-12-26 o 16:00 +48 665 763 670 (WA) i 517-459-221 ustalili z +48 500 111 222 (nieznany) i @whatsapp_48665763670:alfred.local"
        cleaned = reg.replace_known_phones_in_text(txt)
        self.assertEqual(
            cleaned,
            "Dnia 2026-12-26 o 16:00 Przemek i Marta ustalili z +48 500 111 222 (nieznany) i Przemek",
        )
        # Valid JSON preserved when normalizing L2 rolling_summary
        raw_json = '{"decisions": ["+48 665 763 670 odbiera Romka"], "tasks": ["+48517459221 kupi bilety"]}'
        cleaned_json = reg.replace_known_phones_in_json(raw_json)
        import json as _json
        parsed = _json.loads(cleaned_json)
        self.assertEqual(parsed["decisions"], ["Przemek odbiera Romka"])
        self.assertEqual(parsed["tasks"], ["Marta kupi bilety"])
        self.assertEqual(reg.normalize_participant("+48 665 763 670 (WA)"), "Przemek")
        self.assertEqual(reg.normalize_participant("48517459221"), "Marta")
        self.assertEqual(reg.normalize_participant("+48 500 111 222 (WA)"), "+48 500 111 222 (WA)")


@unittest.skipUnless(LIVE, "Set ALFRED_LIVE_TESTS=1 for live PostgreSQL persons directory E2E")
class TestPersonsDirectoryLivePostgres(unittest.TestCase):
    def test_live_person_crud_link_contact_and_message_remap(self) -> None:
        pg = PostgresStore()
        pid = f"test_osoba_{os.getpid()}"
        msg_ids: list[int] = []
        l2_sid = f"l2:test:remap_{pid}"
        l3_fid: int | None = None
        dig_id: int | None = None
        try:
            # Core owners cannot be deleted
            with self.assertRaises(PermissionError):
                pg.delete_person("przemek")

            # Insert test person with phone & Messenger mapping
            prof = PersonProfile(
                person_id=pid,
                display_name="Ciocia Krystyna",
                voice_access="none",
                relation="rodzina",
                grammatical_gender="f",
                name_forms={"D": "Cioci Krystyny"},
                phone_number="+48 699-888-777",
                messenger_ids=("1000777666555",),
                messenger_names=("Krystyna Kowalska",),
                aliases=("Ciocia",),
            )
            pg.upsert_person(prof)
            loaded = pg.load_persons().get(pid)
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertEqual(loaded.phone_number, "+48699888777")
            self.assertIn("1000777666555", loaded.messenger_ids)

            # Seed 3 archived messages (WA by phone, Signal by phone, Messenger by FB MXID)
            for plat, eid, sid, sname in (
                ("whatsapp", f"t_wa_{pid}", "@whatsapp_48699888777:alfred.local", "+48699888777 (WA)"),
                ("signal", f"t_sig_{pid}", "+48699888777", "+48699888777"),
                ("messenger", f"t_fb_{pid}", "@facebook_1000777666555:alfred.local", "Krystyna Kowalska (FB)"),
            ):
                mid = pg.save_archived_message(
                    platform=plat,
                    external_event_id=eid,
                    chat_id=f"!chat_{eid}",
                    chat_name="+48 699 888 777 (WA)",
                    is_group=False,
                    sender_name=sname,
                    sender_id=sid,
                    owner_user_id="przemek",
                    scope="HOUSEHOLD",
                    content=f"Cześć {pid}",
                )
                assert mid is not None
                msg_ids.append(mid)

            # Seed L2, L3, and Digest rows containing the raw spaced phone number!
            pg.upsert_l2_state(
                session_id=l2_sid,
                zone="chat:whatsapp",
                state={
                    "participants": ["+48 699 888 777 (WA)", "Przemek"],
                    "topic": "Czat z +48 699 888 777",
                    "decisions": ["+48 699 888 777 przyjedzie w niedzielę"],
                    "tasks": [],
                    "open_questions": [],
                    "positions": ["+48699888777 potwierdziła"],
                },
            )
            l3_fid = pg.save_l3_fact_candidate(
                scope="HOUSEHOLD",
                owner_id="przemek",
                category="family",
                content="+48 699 888 777 mieszka w Poznaniu.",
                source="[dreaming] czat +48 699 888 777",
                confirmed=True,
            )
            dig_id = pg.save_message_digest(
                platform="whatsapp",
                chat_id=f"!chat_t_wa_{pid}",
                chat_name="+48 699 888 777 (WA)",
                owner_user_id="przemek",
                scope="HOUSEHOLD",
                summary="+48 699 888 777 zapytała o obiad.",
                action_today=False,
                source_msg_ids=[msg_ids[0]],
            )

            # Retroactive remap maps messages AND cleans raw phone numbers across L2, L3, digests & 1:1 chat_name!
            rm = pg.remap_archived_messages_to_persons(normalize_sender_names=True)
            self.assertEqual(rm["by_person"].get(pid), 3)
            self.assertGreaterEqual(rm["chat_names_cleaned"], 3)
            self.assertGreaterEqual(rm["l2_updated"], 1)
            self.assertGreaterEqual(rm["l3_updated"], 1)
            self.assertGreaterEqual(rm["digests_updated"], 1)
            with pg._tx() as cur:
                cur.execute(
                    "SELECT sender_person_id, sender_name, chat_name FROM messages_archive WHERE msg_id = ANY(%s)",
                    (msg_ids,),
                )
                rows = cur.fetchall()
                self.assertEqual(len(rows), 3)
                for spid, sname, cname in rows:
                    self.assertEqual(spid, pid)
                    self.assertEqual(sname, "Ciocia Krystyna")
                    self.assertEqual(cname, "Ciocia Krystyna")
                cur.execute("SELECT participants, active_topic, rolling_summary FROM memory_l2 WHERE session_id = %s", (l2_sid,))
                l2_parts, l2_topic, l2_sum = cur.fetchone()
                self.assertEqual(l2_parts, ["Ciocia Krystyna", "Przemek"])
                self.assertEqual(l2_topic, "Czat z Ciocia Krystyna")
                self.assertIn("Ciocia Krystyna przyjedzie", l2_sum)
                self.assertNotIn("699", l2_sum)
                cur.execute("SELECT content, source FROM memory_l3 WHERE fact_id = %s", (l3_fid,))
                l3_c, l3_s = cur.fetchone()
                self.assertEqual(l3_c, "Ciocia Krystyna mieszka w Poznaniu.")
                self.assertIn("Ciocia Krystyna", l3_s)
                cur.execute("SELECT chat_name, summary FROM message_digests WHERE digest_id = %s", (dig_id,))
                d_cn, d_sum = cur.fetchone()
                self.assertEqual(d_cn, "Ciocia Krystyna")
                self.assertEqual(d_sum, "Ciocia Krystyna zapytała o obiad.")

            # Link an additional WhatsApp LID onto the same person
            linked = pg.link_contact_to_person(
                person_id=pid,
                platform="whatsapp",
                contact_id="lid-999111222333",
                contact_name="Krysia",
                phone="",
                remap_messages=False,
            )
            self.assertIn("lid-999111222333", linked["person"]["whatsapp_ids"])
            self.assertIn("Krysia", linked["person"]["aliases"])

            # Cross-panel `person:<id>` filter in Memory Browser returns all 3 messages for this person!
            browsed = pg.admin_browse_memory("messages", query=f"person:{pid}", include_vaults=True, limit=20)
            self.assertEqual(len(browsed), 3)
            self.assertTrue(all(r["sender_person_id"] == pid for r in browsed))

            # Unlink a single WhatsApp LID and alias cleanly without touching other fields
            unlinked = pg.unlink_contact_from_person(person_id=pid, field="whatsapp_id", value="lid-999111222333")
            self.assertNotIn("lid-999111222333", unlinked["person"]["whatsapp_ids"])
            self.assertEqual(unlinked["person"]["phone_number"], "+48699888777")
            unlinked2 = pg.unlink_contact_from_person(person_id=pid, field="alias", value="Krysia")
            self.assertNotIn("Krysia", unlinked2["person"]["aliases"])

            # Sync KG entity and verify list_persons_with_stats exposes kg_entity_id link
            pg.upsert_kg_entity(kind="person", name="Ciocia Krystyna", aliases=["Ciocia"], scope="HOUSEHOLD")
            stats_rows = pg.list_persons_with_stats()
            match_row = next((r for r in stats_rows if r["person_id"] == pid), None)
            self.assertIsNotNone(match_row)
            assert match_row is not None
            self.assertIsInstance(match_row["kg_entity_id"], int)
            self.assertEqual(match_row["kg_entity_name"], "Ciocia Krystyna")
        finally:
            with pg._tx() as cur:
                if dig_id is not None:
                    cur.execute("DELETE FROM message_digests WHERE digest_id = %s", (dig_id,))
                if l3_fid is not None:
                    cur.execute("DELETE FROM memory_l3 WHERE fact_id = %s", (l3_fid,))
                cur.execute("DELETE FROM memory_l2 WHERE session_id = %s", (l2_sid,))
                if msg_ids:
                    cur.execute("DELETE FROM messages_archive WHERE msg_id = ANY(%s)", (msg_ids,))
                cur.execute("DELETE FROM kg_entities WHERE name = 'Ciocia Krystyna'")
                cur.execute("DELETE FROM persons WHERE person_id = %s", (pid,))


if __name__ == "__main__":
    unittest.main()
