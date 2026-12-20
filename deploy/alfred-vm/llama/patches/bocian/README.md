# Poprawka do llama.cpp dla Bociana S

Tu trafia `nvfp4_act_sat.patch` z repozytorium modelu (`localhost-pl/Bocian-35B-A3B-GGUF`, licencja MIT). Bez niej Bocian pisze zepsuty tekst (był trenowany z kwantyzacją aktywacji, której czysty llama.cpp nie odtwarza).

```bash
cd ~/git/alfred/deploy/alfred-vm
cp /srv/models/bocian/nvfp4_act_sat.patch llama/patches/bocian/
sha256sum llama/patches/bocian/nvfp4_act_sat.patch
```

- Plik nie jest w git (`.gitignore`) — kopiujemy go z pobranego modelu.
- Przegląd z 20.12: dodaje 115 linii obliczeń w `src/llama-graph.*` i `src/llama-model.*`, bez połączeń sieciowych i uruchamiania poleceń. Pasuje tylko do `llama.cpp` w wersji `c873d177` (`compose.yaml`).
- Budowa obrazu wypisuje skrót SHA-256 poprawki. Plik `SHA256SUMS` w tym katalogu (w git) przypina przejrzaną wersję: gdy jest, budowa sprawdza poprawkę (`sha256sum -c`) i przerywa się przy innej — np. po aktualizacji w repozytorium modelu, której nikt jeszcze nie przejrzał.
