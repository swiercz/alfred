# Alfred w VM 107 — Docker Compose

Pierwsza część wdrożenia: model ciągły **Bocian S 1.01** z czatem w przeglądarce, a zamiast niego (np. nocą) **Qwen3.8-27B**. Kolejne usługi Alfreda i HPS-u dojdą do tego samego projektu. Podział rdzeni, pamięci i sieci: [docs/newton-przygotowanie.md](../../docs/newton-przygotowanie.md), rozdz. 3.2; pomiary: [docs/cpu-numa.md](../../docs/cpu-numa.md), rozdz. 3.

| Usługa | Co to | vCPU gościa | Pamięć | Sieć | Port |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `bocian` | `llama-server` z `llama.cpp` `c873d177` i poprawką autorów modelu | 24–37 | węzeł 1 (`numactl --membind=1`), wagi i osadzenia `ple` w pamięci procesu (`--load-mode none --lazy-mode off`; maszyna bez swapu, więc nie wypadną z RAM) | `models` — wewnętrzna, bez internetu | — |
| `qwen` (profil `night`) | `llama-server` z `llama.cpp` `ddf699022` | 24–37, zamiast Bociana | węzeł 1, `--load-mode none` | `models` | — |
| `webui` | Caddy: HTTPS z własnym urzędem certyfikacji przed wbudowanym czatem `llama-server`, bez logowania (maszyna jest osiągalna tylko z sieci domowej przez VPN) | 10–23 | — | `models` i `front` | 8443 (Bocian), 8444 (Qwen) |

Pliki: [compose.yaml](compose.yaml) (usługi), [llama/](llama/) (obraz `llama-server`: `Dockerfile`, `entrypoint.sh`, `patches/`), [caddy/Caddyfile](caddy/Caddyfile) (czat), [.env.example](.env.example) (wzór ustawień), [setup-host.sh](setup-host.sh) (Docker i ustawienia maszyny), [tools/speed-test.sh](tools/speed-test.sh) (pomiar szybkości modelu).

## Uruchomienie

Polecenia w VM 107 jako `swiercz`.

### 0. Kod i testowe serwery

```bash
cd ~/git/alfred && git pull
pkill -f llama-server; sleep 2; pgrep -a llama-server
```

`git pull` pobiera ten katalog (po wypchnięciu zmian z Maca). Testowe serwery z 20.12 zajmują rdzenie 24–37 i pamięć węzła 1 — kontener by z nimi konkurował. `pgrep` nie powinien nic wypisać.

### 1. Docker i ustawienia maszyny (raz)

Najpierw sprawdź, że adresów 10.217.0.0/16 nie używa żadna sieć (mieszkanie, VPN, OPNsense) — Docker zajmie je na swoje sieci wewnętrzne. Jeśli są zajęte, zmień dwa adresy w `setup-host.sh`.

```bash
cd ~/git/alfred/deploy/alfred-vm
less setup-host.sh
sudo sh setup-host.sh
exit
```

Skrypt:
1. zmniejsza bufor zapisu (`vm.dirty_background_bytes` 256 MB, `vm.dirty_bytes` 1 GB) — duże zapisy, np. pobieranie modeli, idą na wspólny dysk NVMe hosta równomiernie, a nie dziesiątkami GB naraz;
2. zapisuje konfigurację Dockera przed instalacją: sieci w 10.217.0.0/16 (domyślne 172.17–31.x mogłyby się pokryć z siecią maszyn 172.23.0.0/16 albo sieciami mieszkania), dzienniki z limitem (5 × 20 MB na kontener), `live-restore` (kontenery działają dalej przy aktualizacji Dockera);
3. instaluje Docker Engine i Compose z oficjalnego repozytorium Dockera; klucz repozytorium sprawdza po odcisku i przerywa, gdy się nie zgadza;
4. dopisuje Cię do grupy `docker` — po ponownym zalogowaniu (`exit` i nowa sesja SSH) `docker` działa bez `sudo`.

### 2. Poprawka Bociana

```bash
cd ~/git/alfred/deploy/alfred-vm
cp /srv/models/bocian/nvfp4_act_sat.patch llama/patches/bocian/
sha256sum llama/patches/bocian/nvfp4_act_sat.patch
```

Plik nie trafia do git. Plik `SHA256SUMS` (w git) przypina przejrzaną wersję poprawki: budowa sprawdza skrót i przerywa się, gdy poprawka jest inna ([llama/patches/bocian/README.md](llama/patches/bocian/README.md)).

### 3. Plik `.env`

```bash
cp .env.example .env
```

Czat działa bez logowania (decyzja z 22.12): maszyna jest osiągalna tylko z sieci domowej przez VPN. W OPNsense porty 8443 i 8444 powinny być otwarte tylko dla zaufanych sieci.

Model: domyślnie Bocian w Q4_K_M przepakowanym z IQ3_S (decyzja z 21.12: ok. 30% szybsze generowanie przy tej samej jakości, [bench/llm](../../bench/llm/README.md)). Plik robi się raz z oryginalnego IQ3_S (`sh bench/llm/series.sh --bocian-q4` albo polecenie z [bench/llm/README.md](../../bench/llm/README.md), „Opcjonalnie”) — to ok. 22 GB zapisu, więc najpierw limit dysku VM 107 z tamtego README. Oryginał: `BOCIAN_MODEL=bocian/Bocian-S-1.01-IQ3_S.gguf` w `.env`.

### 4. Budowa i start

```bash
docker compose build bocian
docker compose up -d
docker compose ps
docker compose logs -f bocian
```

- **Budowa** (szac. 5–10 min) pobiera `llama.cpp` z GitHuba i pakiety Debiana, nakłada poprawkę i kompiluje pod ten procesor na wszystkich 48 vCPU — dlatego przed startem modelu. Potrzebuje internetu.
- **Start:** wczytanie wag do pamięci procesu na węźle 1 (`--load-mode none`, bez `mmap`; ta wersja `llama.cpp` nie ma już `--mlock`). Maszyna nie ma swapu, więc wagi i tak nie wypadną z RAM — blokowanie (`--load-mode mlock`) nic tu nie daje, a `llama.cpp` nie blokuje wag przepakowanych dla AVX2 (bufor `CPU_REPACK`); próba z 21.12 kończyła się ostrzeżeniem `failed to mlock`. Wagi są kopią w pamięci procesu, więc pamięć podręczna plików nie musi być czyszczona: gdy pliki są w pamięci maszyny, start trwa szac. kilkanaście–kilkadziesiąt sekund, inaczej kontener czyta ok. 33 GB z dysku (wagi Q4_K_M i osadzenia `ple`) — 21.12 ok. 1 min; w tym czasie nie uruchamiaj innych dużych operacji dyskowych. Osadzenia są w całości w RAM (`--lazy-mode off`, +11,5 GB): czytane na żądanie (`--lazy-mode`) brałyby wiersze z dysku przy generowaniu, a dysk Newtona bywa zapchany. Ostrzeżenia `model has unused tensor blk.40.*` to głowica dekodowania spekulatywnego MTP, której nie używamy (była wolniejsza) — nie jest wczytywana. `docker compose ps` pokazuje `health: starting`, potem `healthy`.
- **Dziennik:** czekaj na `server is listening`; Ctrl+C kończy podgląd, kontener działa dalej. Działanie poprawki widać po odpowiedziach: bez niej model pisze zepsuty tekst. Wpis `NVFP4 activation saturation for N weights` jest na poziomie INFO biblioteki i przy domyślnym dzienniku serwera się nie pokazuje.

### 5. Sprawdzenie przypięcia i szybkości

```bash
p=$(pgrep -f 'alias bocian')
taskset -cp $p
sudo numastat -p $p | tail -1
sudo grep -E 'VmRSS|VmLck' /proc/$p/status
sh tools/speed-test.sh
```

Oczekiwane:
- `taskset`: `24-37`;
- `numastat`: prawie cała pamięć w kolumnie `Node 1`;
- `VmRSS`: szac. 32–35 GB (wagi Q4_K_M i osadzenia `ple`), `VmLck`: 0 (bez blokowania — zbyteczne bez swapu);
- szybkość jak w testach z 21.12 (Q4_K_M): prompt ok. 52 t/s, generowanie ok. 12 t/s (oryginał IQ3_S: 45 i 9–9,5).

Generowanie wyraźnie wolniejsze (szac. 8 t/s i mniej) i dużo pamięci w `Node 0` oznacza wagi na złym węźle — sprawdź w dzienniku (`docker compose logs bocian | head`), czy jest `entrypoint: memory on NUMA node 1` i nie ma błędu `set_mempolicy`, potem `docker compose restart bocian`.

**Strojenie serwera** (22.12). Na CPU wąskim gardłem jest wczytywanie promptu (ok. 50 tokenów/s), więc najważniejsze są pamięć podręczna promptu i szybkość wczytywania długiego promptu:

```bash
sh tools/cache-test.sh                                    # ok. 2 min
BOCIAN_EXTRA_ARGS='-ub 2048' docker compose up -d bocian  # próba opcji; po „healthy” znowu cache-test.sh
docker compose up -d bocian                               # powrót do ustawień z compose.yaml
```

- **`cache-test.sh`:** pytanie z promptem systemowym ok. 2 tys. tokenów, potem kolejne z tym samym początkiem, także po dwóch obcych zapytaniach, które zajmują oba sloty. Dla każdego wypisuje, ile tokenów serwer przetworzył, a ile wziął z pamięci. Gdy pamięć działa, pytania B i D przetwarzają tylko kilkadziesiąt tokenów. Pierwsze (zimne) pytanie mierzy też szybkość wczytywania długiego promptu.
- **`BOCIAN_EXTRA_ARGS`:** dodatkowe opcje `llama-server` na czas próby, bez zmiany `compose.yaml`. Zmienna w poleceniu ma pierwszeństwo przed `.env`. Restart bierze wagi z pamięci maszyny, więc trwa kilkadziesiąt sekund.
- **Wyniki (22.12):** pierwsze pytanie z promptem systemowym 2127 tokenów — 41,3 s (51,6 tokena/s); kolejne z tym samym początkiem — 25 tokenów przetworzonych, 2102 z pamięci, 0,8 s, także po dwóch obcych zapytaniach, które zajęły oba sloty (stan wrócił z pamięci podręcznej w RAM). `-ub 2048` nic nie zmienia (41,4 s), więc zostaje domyślne. Duże strony pamięci działają (`AnonHugePages` ≈ `Rss` procesu, THP `always`).

### 6. Czat w przeglądarce

- Adres: **https://172.23.0.7:8443** (Bocian). Z mieszkania przez VPN potrzebna reguła w OPNsense: TCP 8443–8444 do 172.23.0.7 tylko z zaufanych sieci.
- **Certyfikat** wystawia własny urząd Caddy. Albo jednorazowo zaakceptuj ostrzeżenie w przeglądarce, albo zaufaj jego certyfikatowi głównemu:
  ```bash
  docker compose cp webui:/data/caddy/pki/authorities/local/root.crt ~/caddy-root.crt
  ```
  - Mac: `scp swiercz@172.23.0.7:caddy-root.crt ~/Downloads/` i `sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain ~/Downloads/caddy-root.crt`;
  - iPhone: wyślij plik (AirDrop), zainstaluj profil, potem Ustawienia → Ogólne → To urządzenie → Ustawienia zaufania certyfikatów → włącz.

  > Klucz tego urzędu leży w wolumenie `alfred_caddy_data` w VM 107. Kto go przejmie, wystawi certyfikat, który urządzenia ufające temu urzędowi przyjmą dla dowolnej strony — dlatego zaufanie tylko na własnych urządzeniach albo zostań przy akceptowaniu ostrzeżenia.
- **Bez logowania** — maszyna jest osiągalna tylko z sieci domowej przez VPN (krok 3).
- **Historia czatu** zostaje w przeglądarce (każde urządzenie ma swoją), na serwerze nic się nie zapisuje.
- **API** zgodne z OpenAI: `https://172.23.0.7:8443/v1` — np. do testów ze skryptów na Macu.

### 7. Qwen zamiast Bociana

```bash
docker compose stop bocian
docker compose --profile night up -d qwen
sh tools/speed-test.sh qwen
```

Czat: **https://172.23.0.7:8444**. Pierwsze uruchomienie buduje obraz Qwena (szac. 5–10 min). Qwen domyślnie myśli przed odpowiedzią, a generuje ok. 2 t/s (Q8_0), więc odpowiedź w czacie może trwać kilka minut; szybszy jest `QWEN_MODEL=qwen/Qwen3.8-27B-UD-Q4_K_M.gguf` w `.env` (ok. 2,9 t/s). Powrót do Bociana:

```bash
docker compose --profile night stop qwen
docker compose start bocian
```

Oba modele liczą na rdzeniach 24–37, więc nigdy nie działają naraz (pomiary z 20.12: dwa procesy na tych samych rdzeniach są wolniejsze). Po restarcie maszyny Bocian startuje sam, chyba że był zatrzymany ręcznie (wtedy `docker compose start bocian`); Qwen nie startuje sam.

## Na co dzień

| Polecenie | Co robi |
| :--- | :--- |
| `docker compose ps` | stan usług |
| `docker compose logs -f --tail 50 bocian` | dziennik modelu |
| `docker compose restart bocian` | restart modelu (wagi z pamięci podręcznej maszyny albo z dysku, szac. od kilkunastu sekund do 4 min) |
| `docker stats --no-stream` | procesor i pamięć kontenerów |
| `docker compose pull webui && docker compose up -d webui` | aktualizacja Caddy |
| `docker compose build bocian && docker compose up -d bocian` | przebudowa obrazu Bociana (np. po nowej poprawce) |
| `docker compose --profile night down` | zatrzymanie i usunięcie kontenerów i sieci; obrazy, wolumeny i modele zostają |

## Gdy coś nie działa

| Objaw | Przyczyna i rada |
| :--- | :--- |
| budowa: `No patches in patches/bocian/` | krok 2 |
| budowa: `sha256sum: WARNING: 1 computed checksum did NOT match` | poprawka inna niż przejrzana (np. nowa wersja w repozytorium modelu) — nie budować, najpierw przegląd i nowy `SHA256SUMS` |
| budowa: `patch does not apply` | poprawka nie pasuje do wersji `llama.cpp` — wersji Bociana w `compose.yaml` nie zmieniać bez nowej poprawki od autorów |
| dziennik: `set_mempolicy: Operation not permitted` albo `No NUMA available` | brak `cap_add: SYS_NICE` w `compose.yaml` |
| dziennik: `failed to mlock` | tylko przy `--load-mode mlock` albo `mmap+mlock` (21.12 blokada bufora 15,8 GiB się nie udała, przyczyna niewyjaśniona) — maszyna nie ma swapu, więc bez znaczenia; zostaw `--load-mode none` |
| dziennik: `error: invalid argument: --mlock` | stary `compose.yaml` — ta wersja `llama.cpp` ma `--load-mode` zamiast `--mlock` (`git pull`) |
| przeglądarka: błąd TLS (a nie ostrzeżenie o certyfikacie) | adres inny niż `UI_HOST` w `.env`; po zmianie `docker compose up -d webui` |
| błąd 502 na porcie 8444 | Qwen nie działa (krok 7) |
| generowanie szac. 8 t/s i mniej | wagi na węźle 0 — krok 5 |

## Uwagi

- **Grupa `docker` daje uprawnienia równe rootowi** — tylko dla Twojego konta.
- **Modele bez internetu:** sieć `models` jest wewnętrzna (`internal: true`), modele nie publikują portów i łączy się z nimi tylko `webui`. Kolejne usługi Alfreda dołączą do tej sieci i będą wołać `http://bocian:8080/v1`.
- **Kontenery bez uprawnień:** `cap_drop: ALL` (modele dostają tylko `SYS_NICE` — bez niej filtr seccomp Dockera blokuje `numactl --membind`), `no-new-privileges`, system plików tylko do odczytu, modele zamontowane tylko do odczytu, użytkownik bez uprawnień.
- **Zapora:** Docker sam zarządza swoimi regułami (iptables-nft). Własne reguły (HPS, `egress_guard`) — tylko w łańcuchu `DOCKER-USER`; bez `flush ruleset` w `/etc/nftables.conf`, bo usunąłby reguły Dockera i odciął kontenery.
- **Internet do budowy:** github.com, deb.debian.org i Docker Hub (obrazy `debian`, `caddy`). Gdy OPNsense ograniczy maszynę do listy adresów, budowa i aktualizacje potrzebują ich na chwilę.
- **Ustawienia Bociana** jak u autorów (`--temp 0.6 --min-p 0.1 --top-k 0 --top-p 1.0`), bez myślenia (`BOCIAN_REASONING=off`), 2 równoległe rozmowy po 32 768 tokenów kontekstu (`-c 65536 -np 2` — `-c` to kontekst wszystkich rozmów razem; do 21.12 było 32 768 na obie, czyli 16 tys. na rozmowę). Więcej nie ma sensu na CPU: pamięć podręczna KV Bociana jest mała (pełną uwagę ma co czwarta warstwa; szac. ok. 22 KB na token, czyli 256 tys. tokenów to ok. 6 GB na rozmowę), ale wczytanie promptu idzie ok. 50 tokenów/s — 32 tys. tokenów to szac. ok. 11 min, a 256 tys. ok. 1,5 h. Myślenie dla pojedynczego zapytania API: `"chat_template_kwargs": {"reasoning_effort": "high"}`.
- **Długie rozmowy:** pamięć podręczna promptu działa także przy hybrydowej budowie Bociana (test z 22.12, krok 5). Serwer robi punkty kontrolne stanu na początku każdej wiadomości użytkownika, więc w rozmowie przetwarza tylko nową wiadomość i ostatnią odpowiedź.
- **Bez logowania:** czat i API są dostępne dla każdego, kto dotrze do 172.23.0.7:8443 lub 8444. Gdy Alfred zacznie wysyłać do Bociana prywatne dane, czat trzeba odciąć od tej instancji albo znowu zabezpieczyć: serwer pokazuje bez hasła m.in. stan slotów z bieżącymi promptami (`/slots`).
- **Open WebUI** — opcja na później (historia na serwerze, konta, dokumenty). Jest dużo cięższy (Python, kilka GB obrazu i ok. 1–2 GB RAM, szac.) i przy starcie pobiera modele z internetu, jeśli nie ustawi się trybu offline. Do rozmów z Bocianem wystarcza wbudowany czat `llama-server`.
