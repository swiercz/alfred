# Porównanie modeli lokalnych na Newtonie — szybkość i jakość

Test do [DESIGN.md](../../DESIGN.md), sekcja 6 pkt 18: **Bocian S 1.01** wobec **Bielik-Minitron 7B v3.0** i **Bielik-4.5B v3.0** (Bielik 4.5B istnieje tylko w wersji v3). Najpierw `llama-bench`, potem ocena jakości na polskich zadaniach Alfreda. Szacunki i wcześniejsze pomiary: [docs/cpu-numa.md](../../docs/cpu-numa.md), rozdz. 3.

**Kwantyzacja jak w Bocianie (IQ3_S, ok. 3,4 bitu na wagę):** oficjalny plik IQ3_S z konta `speakleash`, a gdy go nie ma — najbliższa oficjalna kwantyzacja 3-bitowa (IQ3_M, IQ3_XS, Q3_K_M, Q3_K_S). Gdy nie ma żadnej, własne IQ3_S z oficjalnego Q8_0, z macierzą ważności (imatrix) liczoną na polskim tekście. Plików GGUF od innych autorów nie używamy (zasada z [newton-przygotowanie.md](../../docs/newton-przygotowanie.md), rozdz. 3.2).

| Plik | Co robi |
| :--- | :--- |
| [pobierz.py](pobierz.py) | szuka oficjalnych GGUF i pobiera kwantyzację najbliższą IQ3_S do `/srv/models/bielik/<model>/` (albo plik źródłowy Q8_0) |
| [kwantyzuj.sh](kwantyzuj.sh) | własne IQ3_S: tekst z polskiej Wikipedii ([kalibracja.py](kalibracja.py)), `llama-imatrix`, `llama-quantize` |
| [bench.sh](bench.sh) | `llama-bench` dla Bielików (jak Qwen 20.12) |
| [serve.sh](serve.sh) | `llama-server` z jednym modelem na rdzeniach modeli (port 18080); `stop` go zatrzymuje |
| [szybkosc.py](szybkosc.py) | szybkość na serwerze tym samym promptem co testy Bociana z 20.12, w tokenach/s i słowach/s |
| [ocena.py](ocena.py), [zadania.json](zadania.json) | 16 polskich zadań z 91 kontrolami automatycznymi; wynik w `wyniki/<model>.json` |
| [raport.py](raport.py) | podsumowanie i raporty: `wyniki/raport.md` oraz `wyniki/raport-slepy.md` do oceny na ślepo |

## Polecenia (VM 107, użytkownik `swiercz`)

### 0. Przygotowanie

```bash
cd ~/git/alfred && git pull
docker compose -f deploy/alfred-vm/compose.yaml stop bocian 2>/dev/null; pkill -f llama-server; sleep 2; pgrep -a llama-server
```

Testy liczą na rdzeniach modeli (vCPU 24–37), więc nic innego nie może na nich działać — `pgrep` nie powinien nic wypisać.

### 1. Pobranie Bielików

```bash
python3 bench/llm/pobierz.py --lista
python3 bench/llm/pobierz.py
```

Pierwsze polecenie tylko pokazuje oficjalne pliki i to, co zostanie wybrane; drugie pobiera (szac. 2–4 GB na model). Jeśli wypisze „brak oficjalnej kwantyzacji 3-bitowej”, pobrało plik źródłowy Q8_0 — wtedy własne IQ3_S (szac. 15–30 min na model; pierwsze uruchomienie dobuduje `llama-imatrix` i `llama-quantize`):

```bash
sh bench/llm/kwantyzuj.sh minitron
sh bench/llm/kwantyzuj.sh bielik45
```

Tekst kalibracyjny (wstępy losowych artykułów polskiej Wikipedii, ok. 300 tys. znaków) pobiera się raz, z przerwami między zapytaniami; gdy Wikipedia odmawia (HTTP 429), skrypt czeka tyle, ile każe serwer. Zamiast tego można wstawić własny polski tekst do `/srv/models/bielik/kalibracja-pl.txt` (co najmniej 200 tys. znaków).

### 2. `llama-bench`

```bash
sh bench/llm/bench.sh
```

Dla każdego Bielika: wczytanie promptu 512 i 2048 tokenów oraz generowanie 128 tokenów, po 2 powtórzenia, 14 rdzeni, pamięć węzła 1. Bociana tu nie ma — `llama-bench` nie obsługuje jego osadzeń `--ple`, więc wszystkie trzy modele porównuje też krok 3 na serwerze.

### 3. Szybkość na serwerze i ocena jakości

```bash
for m in bocian minitron bielik45; do
  sh bench/llm/serve.sh $m && python3 bench/llm/szybkosc.py && python3 bench/llm/ocena.py
  sh bench/llm/serve.sh stop
done
python3 bench/llm/raport.py
```

- `serve.sh` uruchamia `llama-server` jak w testach Bociana: 14 wątków na vCPU 24–37, pamięć węzła 1 (pliki modelu najpierw usuwane z pamięci podręcznej), `-fa on`, kontekst 8192. Bocian — z wersji z poprawką, z `--ple` i bez myślenia; Bieliki — z bieżącego `llama.cpp`.
- `szybkosc.py` — prompt „Wrocław to miasto nad Odrą.” × 80 i 128 tokenów wyjścia. Modele mają różne tokenizery, dlatego także słowa na sekundę.
- `ocena.py` — zadania: przyrosty L2, streszczenia wiadomości, notatka głosowa, odmiana imion, fakty w JSON, wywołania narzędzi, data względna, krótkie decyzje, brak informacji i odpowiedź głosowa. Wszystkie modele dostają te same zapytania i to samo próbkowanie (temperatura 0,2, min_p 0,1, seed 42), bez pamięci podręcznej promptu. Kontrole automatyczne sprawdzają fakty, format i formy wyrazów; stylu nie oceniają.
- Szac. 5–10 min na model.

### 4. Wyniki

- Do rozmowy: tabele z `bench.sh`, wiersze z `szybkosc.py` i podsumowanie z `raport.py`.
- Ocena na ślepo: `bench/llm/wyniki/raport-slepy.md` (modele jako A, B, C). Oceń odpowiedzi w skali 1–5 (tabela na końcu), dopiero potem otwórz `klucz.json`. Pełny raport z niezaliczonymi kontrolami: `raport.md`.
- Na Maca: `scp -r swiercz@172.23.0.7:git/alfred/bench/llm/wyniki ~/Downloads/alfred-wyniki`. Dane są syntetyczne (imiona domowników tylko w zadaniach z odmianą), więc wyniki mogą trafić do repozytorium.

### 5. Na koniec

```bash
docker compose -f ~/git/alfred/deploy/alfred-vm/compose.yaml start bocian
```

## Opcjonalnie

- **Q4_K_M jako punkt odniesienia:** `python3 bench/llm/pobierz.py minitron --kwant Q4_K_M`, potem `sh bench/llm/serve.sh minitron Q4_K_M` (wzorzec wybiera plik, gdy w katalogu modelu jest ich kilka).
- **Bielik-PL-Minitron** (polski tokenizer): `python3 bench/llm/pobierz.py pl-minitron` i `pl-minitron` w pętli z kroku 3.
- **Inny serwer:** skrypty Pythona czytają adres z `LLM_URL` (domyślnie `http://127.0.0.1:18080`).
