# Poprawka do llama.cpp dla Bociana S

Tu trafia `nvfp4_act_sat.patch` z repozytorium modelu (`localhost-pl/Bocian-35B-A3B-GGUF`, licencja MIT). Bez niej Bocian pisze zepsuty tekst (był trenowany z kwantyzacją aktywacji, której czysty llama.cpp nie odtwarza).

```bash
cd ~/git/alfred/deploy/alfred-vm
cp /srv/models/bocian/nvfp4_act_sat.patch llama/patches/bocian/
sha256sum llama/patches/bocian/nvfp4_act_sat.patch
```

- Plik nie jest w git (`.gitignore`) — kopiujemy go z pobranego modelu.
- Przegląd z 20.12: dodaje 115 linii obliczeń w `src/llama-graph.*` i `src/llama-model.*`, bez połączeń sieciowych i uruchamiania poleceń. Pasuje tylko do `llama.cpp` w wersji `c873d177` (`compose.yaml`).
- Budowa obrazu wypisuje skrót SHA-256 poprawki. Plik `SHA256SUMS` w tym katalogu (w git) przypina przejrzaną wersję: budowa sprawdza poprawkę (`sha256sum -c`) i przerywa się przy innej — np. po aktualizacji w repozytorium modelu, której nikt jeszcze nie przejrzał.
- Przypięta wersja (21.12): `34f09a1a…09f1` — plik pobrany na VM 20.12, identyczny z plikiem w repozytorium modelu z 21.12 (sprawdzone). Dodaje 115 linii (bez usuwania) w czterech plikach; jedyny kontakt ze środowiskiem to odczyt zmiennej `LLAMA_NVFP4_ACT_SAT` (`0` wyłącza nasycenie aktywacji — tylko do diagnostyki, nie ustawiać).
- Działanie widać po odpowiedziach: bez poprawki model pisze zepsuty tekst. Wpis `NVFP4 activation saturation for N weights` jest na poziomie INFO biblioteki i przy domyślnym dzienniku serwera się nie pokazuje (21.12).
