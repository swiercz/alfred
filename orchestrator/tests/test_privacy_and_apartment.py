"""Unit tests for house modes, REMOTE_AUDIENCE overlay, L3 privacy filtering, and apartment config."""

from __future__ import annotations

import unittest

from orchestrator.apartment import APARTMENT_ZONES, build_default_safety_policy
from orchestrator.privacy import (
    VISIBILITY_PRESETS,
    CallSignals,
    HouseMode,
    L3Fact,
    PresentPerson,
    filter_l3_facts,
    resolve_privacy_state,
    resolve_visibility_spec,
    visibility_label_for,
)
from orchestrator.safety import SecurityViolationError


class TestPrivacyAndModes(unittest.TestCase):
    def setUp(self) -> None:
        self.przemek = PresentPerson("przemek", "owner", zone="salon")
        self.marta = PresentPerson("marta", "owner", zone="salon")
        self.romek = PresentPerson("romek", "child", is_child=True, zone="salon")
        self.tomek = PresentPerson("tomek", "guest", zone="salon")
        self.babcia = PresentPerson("zosia", "relative", zone="salon")
        self.stranger = PresentPerson("unknown_1", "stranger", zone="salon")

        self.facts = [
            L3Fact(1, "HOUSEHOLD", "Basen Romka we wtorki o 17:00", "marta",
                   flags=frozenset({"RELATIVES", "CARETAKER"}),
                   known_to=frozenset({"przemek", "marta", "romek", "zosia"})),
            L3Fact(2, "HOUSEHOLD", "Prezent dla Romka na urodziny: rower", "przemek",
                   flags=frozenset({"HIDE_FROM_CHILDREN"}),
                   known_to=frozenset({"przemek", "marta"})),
            L3Fact(3, "PRIVATE:przemek", "Kolczyki dla Marty na urodziny", "przemek",
                   hidden_from=frozenset({"marta"})),
            L3Fact(4, "PRIVATE:marta", "Wizyta Marty u fizjoterapeuty", "marta"),
            L3Fact(5, "HOUSEHOLD", "Kolacja we czwórkę w piątek o 19:00", "przemek",
                   known_to=frozenset({"przemek", "marta", "tomek"})),
        ]

    def test_mode_precedence(self) -> None:
        self.assertEqual(resolve_privacy_state([]).mode, HouseMode.EMPTY)
        self.assertEqual(resolve_privacy_state([self.przemek]).mode, HouseMode.SOLO_PRZEMEK)
        self.assertEqual(resolve_privacy_state([self.marta]).mode, HouseMode.SOLO_MARTA)
        self.assertEqual(resolve_privacy_state([self.przemek, self.marta]).mode, HouseMode.FAMILY)
        self.assertEqual(resolve_privacy_state([self.przemek, self.babcia]).mode, HouseMode.RELATIVES)
        self.assertEqual(resolve_privacy_state([self.przemek, self.babcia, self.tomek]).mode, HouseMode.GUESTS)
        self.assertEqual(resolve_privacy_state([self.przemek, self.tomek, self.stranger]).mode, HouseMode.STRANGERS)

    def test_remote_audience_triggers(self) -> None:
        # One-sided speech with single person in apartment -> REMOTE_AUDIENCE on, recording off
        st1 = resolve_privacy_state([self.przemek], call_signals=CallSignals(one_sided_speech=True))
        self.assertTrue(st1.remote_audience)
        self.assertFalse(st1.allow_recording)

        # One-sided speech even when Marta is in another room -> REMOTE_AUDIENCE on
        marta_kitchen = PresentPerson("marta", "owner", zone="kuchnia")
        przemek_office = PresentPerson("przemek", "owner", zone="biuro")
        st2 = resolve_privacy_state(
            [przemek_office, marta_kitchen],
            call_signals=CallSignals(one_sided_speech=True),
            active_zone="biuro",
        )
        self.assertTrue(st2.remote_audience)

        # Monologue with pauses + laptop audio when alone in office -> REMOTE_AUDIENCE on
        st3 = resolve_privacy_state(
            [przemek_office, marta_kitchen],
            call_signals=CallSignals(speech_pauses_monologue=True, laptop_call_audio=True),
            active_zone="biuro",
        )
        self.assertTrue(st3.remote_audience)

        # Normal two-person conversation in same zone without call signals -> REMOTE_AUDIENCE off
        st4 = resolve_privacy_state([self.przemek, self.marta], call_signals=CallSignals(), active_zone="salon")
        self.assertFalse(st4.remote_audience)
        self.assertTrue(st4.allow_recording)

    def test_public_channel_filtering_by_mode(self) -> None:
        # SOLO_PRZEMEK: sees HOUSEHOLD + PRIVATE:przemek (vault logged), never PRIVATE:marta
        vault_reads: list[int] = []
        st_solo = resolve_privacy_state([self.przemek])
        allowed, note = filter_l3_facts(
            self.facts, st_solo, channel="public", requester_id="przemek",
            on_vault_read=lambda f: vault_reads.append(f.fact_id),
        )
        self.assertEqual({f.fact_id for f in allowed}, {1, 2, 3, 5})
        self.assertEqual(vault_reads, [3])
        self.assertIsNotNone(note)  # fact 4 withheld

        # FAMILY with child Romek: HIDE_FROM_CHILDREN (2) and all PRIVATE (3, 4) withheld
        st_fam = resolve_privacy_state([self.przemek, self.marta, self.romek])
        self.assertTrue(st_fam.children_present)
        allowed_fam, _ = filter_l3_facts(self.facts, st_fam, channel="public", requester_id="przemek")
        self.assertEqual({f.fact_id for f in allowed_fam}, {1, 5})

        # GUESTS (Przemek + Marta + Tomek): ONLY fact 5 has known_to covering all 3!
        st_guests = resolve_privacy_state([self.przemek, self.marta, self.tomek])
        allowed_g, note_g = filter_l3_facts(self.facts, st_guests, channel="public", requester_id="marta")
        self.assertEqual({f.fact_id for f in allowed_g}, {5})
        self.assertIn("Signal", note_g or "")

        # REMOTE_AUDIENCE: zero facts spoken aloud
        st_call = resolve_privacy_state([self.przemek], call_signals=CallSignals(one_sided_speech=True))
        allowed_c, note_c = filter_l3_facts(self.facts, st_call, channel="public", requester_id="przemek")
        self.assertEqual(allowed_c, [])
        self.assertIn("Signal", note_c or "")

    def test_private_channel_respects_vaults_and_hidden_from(self) -> None:
        st_guests = resolve_privacy_state([self.przemek, self.marta, self.tomek])
        allowed_m, note_m = filter_l3_facts(self.facts, st_guests, channel="private", requester_id="marta")
        # Marta gets HOUSEHOLD (1, 2, 5) + PRIVATE:marta (4), NEVER PRIVATE:przemek (3)
        self.assertEqual({f.fact_id for f in allowed_m}, {1, 2, 4, 5})
        self.assertIsNone(note_m)

    def test_apartment_zones_and_policy(self) -> None:
        self.assertFalse(APARTMENT_ZONES["lazienka"].has_microphone)
        self.assertTrue(APARTMENT_ZONES["salon"].has_microphone)
        policy = build_default_safety_policy()
        policy.check_ha_call("light", "turn_off", "light.kuchnia")
        with self.assertRaises(SecurityViolationError):
            policy.check_ha_call("light", "turn_on", "light.garaz")

    def test_visibility_presets_public_and_secret_filtering(self) -> None:
        # All 9 visibility presets resolve cleanly and produce readable Polish labels
        self.assertGreaterEqual(len(VISIBILITY_PRESETS), 9)
        for pid in VISIBILITY_PRESETS:
            spec = resolve_visibility_spec(preset=pid)
            self.assertIn(spec["scope"], {"HOUSEHOLD", "PRIVATE:przemek", "PRIVATE:marta"})
            lbl = visibility_label_for(str(spec["scope"]), list(spec["flags"]))
            self.assertTrue(len(lbl) > 3)

        # Vault consistency: PRIVATE:przemek strips PUBLIC/RELATIVES/CARETAKER and hides from Marta; invalid scope rejected
        priv_spec = resolve_visibility_spec(scope="PRIVATE:przemek", flags=["PUBLIC", "RELATIVES", "SECRET"])
        self.assertEqual(priv_spec["flags"], ["SECRET"])
        self.assertIn("marta", priv_spec["hidden_from"])
        with self.assertRaises(ValueError):
            resolve_visibility_spec(scope="UNKNOWN_SCOPE")

        # PUBLIC flag allows speaking fact even in GUESTS & RELATIVES modes; SECRET stays strictly out of FAMILY
        pub_fact = L3Fact(10, "HOUSEHOLD", "Hasło do Wi-Fi gości to Dom123", "przemek", flags=frozenset({"PUBLIC"}))
        rel_fact = L3Fact(11, "HOUSEHOLD", "Zupa dla dziadków stoi w lodówce", "marta", flags=frozenset({"RELATIVES"}))
        sec_fact = L3Fact(12, "PRIVATE:przemek", "Niespodzianka dla Marty", "przemek", flags=frozenset({"SECRET"}))

        st_guests = resolve_privacy_state([self.przemek, self.tomek])
        al_g, _ = filter_l3_facts([pub_fact, rel_fact, sec_fact], st_guests, channel="public", requester_id="przemek")
        self.assertEqual({f.fact_id for f in al_g}, {10})

        st_rel = resolve_privacy_state([self.przemek, self.babcia])
        al_r, _ = filter_l3_facts([pub_fact, rel_fact, sec_fact], st_rel, channel="public", requester_id="przemek")
        self.assertEqual({f.fact_id for f in al_r}, {10, 11})

        st_fam = resolve_privacy_state([self.przemek, self.marta])
        al_f, _ = filter_l3_facts([pub_fact, rel_fact, sec_fact], st_fam, channel="public", requester_id="przemek")
        self.assertEqual({f.fact_id for f in al_f}, {10, 11})

        st_strangers = resolve_privacy_state([self.przemek, self.stranger])
        al_s, _ = filter_l3_facts([pub_fact, rel_fact, sec_fact], st_strangers, channel="public", requester_id="przemek")
        self.assertEqual(al_s, [])


if __name__ == "__main__":
    unittest.main()
