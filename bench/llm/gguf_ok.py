#!/usr/bin/env python3
"""Sprawdza, czy plik GGUF jest kompletny: czyta nagłówek i opisy tensorów, liczy wymagany rozmiar
i porównuje go z rozmiarem pliku. Wykrywa przerwane pobieranie albo kwantyzację.

Użycie: python3 bench/llm/gguf_ok.py plik.gguf [...]
Kod wyjścia: 0 — wszystkie kompletne, 1 — któryś urwany albo uszkodzony, 2 — nie umiem sprawdzić
(np. nieznany typ tensora), ale nic nie wskazuje na urwanie.
"""
import os
import struct
import sys

# ggml_type -> (bajty na blok, wartości w bloku)
TYPY = {0: (4, 1), 1: (2, 1), 2: (18, 32), 3: (20, 32), 6: (22, 32), 7: (24, 32), 8: (34, 32), 9: (36, 32),
        10: (84, 256), 11: (110, 256), 12: (144, 256), 13: (176, 256), 14: (210, 256), 15: (292, 256),
        16: (66, 256), 17: (74, 256), 18: (98, 256), 19: (50, 256), 20: (18, 32), 21: (110, 256),
        22: (82, 256), 23: (136, 256), 24: (1, 1), 25: (2, 1), 26: (4, 1), 27: (8, 1), 28: (8, 1),
        29: (56, 256), 30: (2, 1), 34: (54, 256), 35: (66, 256), 39: (17, 32)}
SKALARY = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}


class Urwany(Exception):
    pass


class NieWiem(Exception):
    pass


def sprawdz(sciezka):
    rozmiar = os.path.getsize(sciezka)
    with open(sciezka, "rb") as f:
        def czytaj(n):
            b = f.read(n)
            if len(b) < n:
                raise Urwany("plik urwany w nagłówku")
            return b

        def u32():
            return struct.unpack("<I", czytaj(4))[0]

        def u64():
            return struct.unpack("<Q", czytaj(8))[0]

        def napis():
            return czytaj(u64()).decode("utf-8", "replace")

        def wartosc(t):
            if t in SKALARY:
                return czytaj(SKALARY[t])
            if t == 8:
                return napis()
            if t == 9:
                typ_el, n = u32(), u64()
                if typ_el in SKALARY:
                    f.seek(SKALARY[typ_el] * n, 1)  # liczb nie potrzebujemy; urwanie wykryje następny odczyt
                    return None
                return [wartosc(typ_el) for _ in range(n)]
            raise NieWiem(f"nieznany typ wartości {t}")

        if czytaj(4) != b"GGUF":
            raise Urwany("to nie jest plik GGUF")
        u32()  # wersja
        n_tensorow, n_kluczy = u64(), u64()
        wyrownanie = 32
        for _ in range(n_kluczy):
            klucz, t = napis(), u32()
            v = wartosc(t)
            if klucz == "general.alignment" and t == 4:
                wyrownanie = struct.unpack("<I", v)[0]
        koniec = 0
        for _ in range(n_tensorow):
            napis()
            wymiary = [u64() for _ in range(u32())]
            typ, przesuniecie = u32(), u64()
            if typ not in TYPY:
                raise NieWiem(f"nieznany typ tensora {typ}")
            bajty, blok = TYPY[typ]
            n = 1
            for w in wymiary:
                n *= w
            koniec = max(koniec, przesuniecie + n // blok * bajty)
        poczatek = f.tell()
        if poczatek > rozmiar:
            raise Urwany("plik urwany w nagłówku")
    poczatek += (-poczatek) % wyrownanie
    return poczatek + koniec, rozmiar


def main():
    kod = 0
    for p in sys.argv[1:]:
        try:
            wymagane, rozmiar = sprawdz(p)
            if rozmiar < wymagane:
                print(f"URWANY  {p}: {rozmiar / 1e9:.2f} z {wymagane / 1e9:.2f} GB")
                kod = 1
            else:
                print(f"OK      {p}: {rozmiar / 1e9:.2f} GB")
        except Urwany as e:
            print(f"URWANY  {p}: {e}")
            kod = 1
        except (NieWiem, OSError, ValueError, struct.error) as e:
            print(f"NIE WIEM {p}: {e}")
            kod = max(kod, 2)
    return kod


if __name__ == "__main__":
    sys.exit(main())
