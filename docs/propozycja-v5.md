# Propozycja „Alfred v5” innego agenta (`newton/`, `wyse/`) — ocena i plan włączenia

> **Na podstawie:** plików dodanych przez Przemka 20.12 — `newton/` (dwa dokumenty projektowe i szkielet kodu w FastAPI: orkiestrator, bramki komunikatorów, agenci proaktywni) i `wyse/` (szkielety czterech pakietów dla Dell Wyse: przechwytywanie dźwięku z kamer, VAD, łączenie strumieni, wysyłka do Newtona) — oraz streszczenia Przemka: orkiestrator, **Bocian S** do ciągłej pracy, **Gemini** do głębokiego myślenia i wiedzy ogólnej (nigdy na surowych transkrypcjach), **Qwen 3.8** nocą i co tydzień do przebudowy bazy wiedzy oraz L1 → L2 i L2 → L3. Punkt odniesienia: DESIGN.md v2.39; zmiany wpisane w v2.40. Liczby oznaczone „szac.” to szacunki do pomiaru.

## 0. W skrócie

- **Propozycja w dużej części pokrywa się z DESIGN.md:** jeden moduł wyjścia do chmury (`egress_guard`, pkt 3.3.E), kaskada tanich mechanizmów przed dużymi modelami ([optymalizacja.md](optymalizacja.md); w propozycji „L0 i L0.5”), surowa transkrypcja tylko lokalnie, Gemini wyłącznie na danych zsyntetyzowanych.
- **Najcenniejsze nowe elementy:**
  - **Bocian S 1.0** jako model ciągły — polski, szybki (MoE), dostrojony do narzędzi i odmiany imion;
  - **Qwen3.8-27B** jako model nocny do porządkowania pamięci i bazy wiedzy;
  - test negatywny wycieku, pamięć podręczna KV w tmpfs, duże strony pamięci (HugePages) dla maszyny wirtualnej;
  - wspólny szkielet agentów proaktywnych z brokerem powiadomień.
- **Do odrzucenia albo zmiany** — rozwiązania sprzeczne z wcześniejszymi decyzjami (rozdz. 4): biometria poza HPS-em, odrzucanie głosów gości, dwukierunkowy WhatsApp i Messenger, sesje zapisywane na dysku, faster-whisper, Presidio usuwające imiona, łączenie dźwięku z kamer w jedną ścieżkę, nazwy L1–L3 dla poziomów modeli.
- **Do decyzji Przemka** (rozdz. 8): L1 → L2 na bieżąco czy nocą, baza (PostgreSQL czy Neo4j + Qdrant), agenci Pepper i giełdowy, miejsce plików propozycji w repozytorium.
- **Kod to szkielet** (ok. 1000 linii, rozdz. 7) — dobry jako inspiracja do etapów 2–4, nie jako baza do wdrożenia.

## 1. Modele — jak je włączyć (DESIGN.md v2.40)

| Rola | Model | Gdzie działa | Zadania | Uwagi |
| :--- | :--- | :--- | :--- | :--- |
| **Model ciągły** (w DESIGN.md wcześniej „model w tle”) | **Bocian S 1.0** (localhost.pl, grudzień 2026) — polska adaptacja Qwen4-35B-A3B: MoE, ok. 35 mld parametrów, ok. 3 mld aktywnych; Apache 2.0; GGUF | dziś CPU, gniazdo 2; później GPU 24 GB | przyrosty L2 co 15–30 s, wyzwalacze Wingmana, klasyfikacja, streszczenia wiadomości, briefingi, kandydaci faktów do L3, odczyt paragonów, polecenia z narzędziami, gdy reguły nie wystarczą, krótkie odpowiedzi i tryb awaryjny bez Gemini | dostrojony do polskich procedur, wywoływania narzędzi (wysokie wyniki w BFCL-PL) i poprawnej odmiany imion (D2). Obsługę obrazu dziedziczy po modelu bazowym — do sprawdzenia na paragonach. Ta sama klasa wielkości co Qwen3.5-35B-A3B, więc analiza GPU się nie zmienia (Q4_K_M ok. 22 GB, IQ4_XS ok. 19 GB — szac.) |
| **Model nocny** | **Qwen3.8-27B** (sierpień 2026) — model gęsty z trybem rozumowania, natywny kontekst 256K, Apache 2.0 | nocą na CPU: gniazdo 2 i wolne rdzenie gniazda 1 (HPS zostaje na swoich); Q5–Q8, szac. 2–4 tokenów/s generowania i 15–30 tokenów/s wczytywania. Z GPU: nocą zamiana modeli | porządkowanie L2 → L3 (duplikaty, sprzeczności, nieaktualne fakty), dziennik dnia, przyrostowa przebudowa bazy wiedzy (osadzenia, powiązania), kontrola jakości przyrostów L2 na próbkach | zmiany treści faktów — do potwierdzenia jak dziś (U16). Pracuje na L2, L3 i streszczeniach wiadomości, nie na surowej transkrypcji (rozdz. 2). Długi kontekst wykorzystywać partiami: wczytanie 256K tokenów na CPU trwałoby godzinami |
| **Gemini** | Argon, Neon, Carbon według pkt 1.7 | chmura, tylko przez `egress_guard` | rozumowanie, wiedza ogólna, mediator, analiza na prośbę | bez zmian: wyłącznie dane zsyntetyzowane, nigdy surowe transkrypcje, wiadomości ani biometria. Imiona mogą trafiać (D2), więc Presidio nie może ich usuwać (rozdz. 4) |
| Kaskada przed modelami | reguły, parsery, wyszukiwanie, małe klasyfikatory | CPU | jak w [optymalizacja.md](optymalizacja.md) | odpowiednik „L0 / L0.5” z propozycji |

**Czy model nocny zdąży na CPU** (szac.): dzienne wejście to ok. 20–60 tys. tokenów (L2 rozmów, streszczenia wiadomości, kandydaci faktów), czyli ok. 15–50 min wczytywania. Wyjście to ok. 3–10 tys. tokenów, czyli ok. 15–55 min generowania, a z oszczędnym trybem rozumowania do ok. 2 h. Mieści się między 1:00 a 6:00. Przebudowa tygodniowa musi być przyrostowa (tylko zmienione grupy faktów); pełne przeczytanie całego L3 na CPU zajęłoby kilka nocy. Z GPU 24 GB (Qwen3.8-27B w Q4 ok. 16,5 GB) nocny przebieg skraca się do kilkunastu minut, ale tylko z zamianą modeli: model nocny na GPU, a model ciągły na tę porę na CPU.

## 2. L1 → L2: na bieżąco czy nocą (do decyzji)

Dziś (DESIGN.md pkt 1.9, 3.2 krok 2): L1 to surowa transkrypcja tylko w RAM przez 5 minut, a L2 powstaje co 15–30 s. Z L2 korzystają Wingman (podpowiedź do 20 s), kontekst gotowy do użycia (odświeżany co 30–60 s) i Gemini — do chmury może trafić tylko L2.

| | **A (polecam): L2 na bieżąco z modelu ciągłego, nocą model nocny pracuje na L2** | **B: model nocny tworzy L2 z surowej transkrypcji całego dnia** |
| :--- | :--- | :--- |
| Świeżość kontekstu w dzień | L2 sprzed kilkudziesięciu sekund | bez przyrostów w dzień Wingman i kontekst nie działają, więc model ciągły i tak jest potrzebny |
| Jakość | model nocny poprawia i scala L2 z całego dnia, a ustalenia przenosi do L3 | najlepsza synteza (mocniejszy model, cały dzień naraz) |
| Prywatność | surowa transkrypcja żyje 5 min | surowa transkrypcja leży do ok. doby (tylko RAM lub tmpfs, kasowana po przebiegu). To zmiana pkt 1.2 i 1.9, dłuższe okno ryzyka przy włamaniu, a polecenie „zapomnij”, tryb prywatny i wideorozmowy wymagają wycinania z dziennego bufora |
| Zmiany w DESIGN.md | wpisane w v2.40 | zmiana retencji L1 i reguł usuwania |

## 3. Co przejąć

| Element z propozycji | Co daje | Gdzie w DESIGN.md | Stan |
| :--- | :--- | :--- | :--- |
| Role modeli: Bocian S 1.0 (ciągły), Qwen3.8-27B (nocny), Gemini (rozumowanie) | polski model do pracy bez przerwy i mocniejszy model do nocnego porządkowania pamięci — bez wysyłania tego do chmury | pkt 1.7, 1.8, 3.2 krok 2, 3.3.A, 3.3.B, sekcja 6 pkt 18, słownik | wpisane (propozycja do testów) |
| Test negatywny wycieku | próba wysłania fragmentu L1, surowej wiadomości albo faktu z sejfu kończy się blokadą i wpisem w dzienniku bez treści | pkt 1.9 (testowalność) | wpisane |
| Pamięć podręczna KV modeli lokalnych w tmpfs (`--cache-reuse`, `--slot-save-path`) | stała część promptu nie jest wczytywana od nowa — na CPU warunek szybkich odpowiedzi trybu awaryjnego | pkt 3.3.A | wpisane |
| Maszyna wirtualna bez swapu, z dużymi stronami pamięci (HugePages 1 GB), przypięta do węzłów NUMA | stabilniejsza i szybsza praca modeli w RAM | pkt 3.3.A | wpisane (do pomiaru) |
| Szkielet agentów proaktywnych (`BaseAgent`, `AgentRegistry`) i broker powiadomień (deduplikacja, priorytety, okna ciszy, zbiorcze podsumowania, wybór kanału według uprawnień) | jeden wzorzec dla istniejących funkcji proaktywnych: briefingów, ostrzeżeń o kosztach, sugestii zakupowych, przypomnień | sekcja 5 (implementacja) | do decyzji (rozdz. 6) |
| Ochrona przed odtworzonym nagraniem i głosem syntetycznym | mniejsze ryzyko polecenia z głośnika, nagrania albo telewizora | pkt 3.2 krok 3 | do rozważenia w etapie 2 — HPS już wiąże głos z pozycją śledzonej osoby (*Speaker-to-Location Binding*), co jest silną ochroną |
| Valkey zamiast Redisa | ten sam protokół, licencja BSD | implementacja | do decyzji (drobne); instancja L1 bez zapisu na dysk (`--save ""`, `--appendonly no`) |
| Etykiety pochodzenia (`origin`, `cloud_eligible`) w każdym rekordzie i kontrakt `AuthContext` | formalny zapis zasad `STRICT_LOCAL` w danych, sprawdzany przez `egress_guard` | sekcja 4 | później, przy schemacie danych |

## 4. Co jest sprzeczne z wcześniejszymi decyzjami (zostaje DESIGN.md)

| W propozycji | W DESIGN.md | Dlaczego zostaje DESIGN.md |
| :--- | :--- | :--- |
| Poziomy modeli nazwane L0, L0.5, L1, L2, L3 | L1–L3 to warstwy pamięci (surowa transkrypcja, synteza rozmowy, fakty) | inaczej „L1 → L2” znaczyłoby dwie różne rzeczy. Modele nazywamy rolami: model ciągły, model nocny, Gemini (słownik, sekcja 7) |
| Bramka biometryczna odrzuca głosy spoza listy, zanim trafią do modeli | wszyscy obecni trafiają do L1 z kategorią osoby; lista dostępu głosowego dotyczy tylko poleceń; biometria jest w HPS-ie | rozmowy z gośćmi są częścią kontekstu (Wingman, pomysły na prezenty); HPS jest niezależny od Alfreda (decyzje z 17–18.12) |
| faster-whisper (`small` i `large-v3`) | Parakeet TDT 0.6B v3 i drugie przejście Canary-1B-v2 w `sherpa-onnx` | lepsza polszczyzna i szybkość na CPU ([transkrypcja.md](transkrypcja.md)) |
| Gemini tylko jako ostateczność, po anonimizacji w Presidio | Gemini jako główny silnik rozumowania na danych zsyntetyzowanych; imiona dozwolone (D2) | usuwanie imion psuje odmianę i sens odpowiedzi. Presidio mogłoby najwyżej dodatkowo wykrywać numery (PESEL, konta, karty, telefony, adresy), ale wymaga polskiej konfiguracji — domyślny silnik nie obsługuje polskiego, a kod po cichu przechodzi wtedy na angielski |
| Dwukierunkowe WhatsApp (WAHA), Messenger (API stron Facebooka) i Gmail (SMTP) | Signal jako jedyny kanał dwukierunkowy (własny numer Alfreda); WhatsApp i Messenger tylko do odczytu, mostki na Galileo (U21, U22) | odpowiedzi z prywatnego konta WhatsApp przez nieoficjalne API grożą blokadą konta i wyglądają jak wiadomości Przemka; API Messengera obsługuje tylko strony, nie prywatne konto |
| Sesje rozmów w Valkey z historią z 5 dni, zapisywane na dysk | L1 tylko w RAM przez 5 min; L2 do końca rozmowy i 24 h | domyślna konfiguracja Valkey zapisuje migawki na dysk — sprzeczne z pkt 1.9 |
| Jedna maszyna wirtualna `alfred-core` z biometrią i bramkami komunikatorów | maszyna Alfreda, osobna maszyna HPS-u, mostki na Galileo | izolacja; HPS działa bez Alfreda (pkt 3.3.L) |
| Bocian na węźle NUMA 0 | gniazdo 1 obsługuje HPS, rozpoznawanie mowy i ścieżkę krytyczną; gniazdo 2 — model ciągły | zgodnie z pkt 3.3.A |
| Dźwięk z Reolinka i Tapo łączony na Wyse'ie w jedną ścieżkę (wygrywa głośniejsze źródło) | osobne strumienie z etykietą pomieszczenia; arbitraż węzłów według pozycji z HPS-u | Reolink jest w salonie, a Tapo w pokoju Romka; jedna ścieżka gubi informację, kto i gdzie mówi |
| Kontekst 262K–1M tokenów dla Qwen3.8 | przetwarzanie partiami | na CPU wczytanie takiego wejścia trwa godzinami |
| Neo4j + Qdrant + Valkey | PostgreSQL (`pgvector`, wyszukiwanie pełnotekstowe po polsku) i Redis dla L1 | do decyzji — rozdz. 5 |

## 5. Baza wiedzy: graf (Neo4j + Qdrant) czy PostgreSQL (do decyzji)

- **Za grafem:** naturalne relacje osób, wydarzeń i prezentów; zapytania wieloetapowe („kto był na urodzinach Romka i co przyniósł”).
- **Przeciw:** dwie dodatkowe usługi z własnymi kopiami zapasowymi i uprawnieniami — zasady dostępu trzeba by egzekwować w trzech miejscach. Neo4j Community to Java z kilkoma GB pamięci na start i większa powierzchnia ataku, a skala jednego domu jest mała.
- **Polecam:** zostać przy PostgreSQL. Relacje mogą być tabelą `relations(subject, predicate, object, scope, valid_from, valid_to, source)` obok faktów L3, wektory w `pgvector`, a model nocny buduje relacje przy porządkowaniu L3. Do grafu wrócić, jeśli zapytania o powiązania okażą się kluczowe (także rozszerzenie Apache AGE w PostgreSQL).

## 6. Agenci proaktywni z propozycji (do decyzji)

- **Broker powiadomień** — warto niezależnie od agentów: deduplikacja, okna ciszy, zbiorcze podsumowania i wybór kanału według uprawnień. Poprawka: „pilne” tylko dla bezpieczeństwa (dym, zalanie, włamanie — te i tak idą przez Home Assistant); w propozycji okazja z oceną 9/10 jest „pilna” i przychodzi także w nocy.
- **Okazje (Pepper.pl)** — jeśli tak, to:
  - połączyć z listą zakupów i (prywatnie, w sejfie) z pomysłami na prezenty;
  - zamiast przeglądarki z zalogowaną sesją użyć kanałów RSS Pepper (do sprawdzenia) — prościej i stabilniej;
  - zainteresowania z L3 oceniać lokalnie (model ciągły), bez chmury;
  - `scripts/login_once.py` to ręczne logowanie przez człowieka (CAPTCHA i 2FA rozwiązuje użytkownik), a nie obejście — komentarz w kodzie był mylący (poprawiony 22.12).
- **Giełda i kryptowaluty (Binance)** — nie było tego w wymaganiach; prosty agent bez danych prywatnych. Jeśli potrzebny — jako zwykły agent przez broker.

## 7. Ocena kodu

- **`newton/app`:**
  - orkiestrator wywołuje tylko Bociana — klient Gemini i anonimizator są tworzone, ale nieużywane;
  - pętla Gmaila jest pusta;
  - biometria i rozpoznawanie mowy liczą się na każdym fragmencie z WebSocketu, bez cięcia na wypowiedzi;
  - brak uwierzytelniania punktów API (`/agents/{name}/run`, webhooki), token Messengera w adresie URL;
  - Valkey z zapisem na dysk; broker wysyła alerty „pilne” od razu, także w nocy.
- **`wyse/`:** zaślepki — VAD energetyczny zamiast Silero, wybór głośniejszego źródła, wysyłka RTP przez `ffmpeg` z pliku.
- **Wniosek:** inspiracja do etapów 2–4 (struktura agentów, broker, kontrakty bramek, konfiguracja `llama-server`), nie baza kodu.

## 8. Pytania do Przemka

1. **L1 → L2:** wariant A (na bieżąco z modelu ciągłego, nocą model nocny na L2 — polecam) czy B (nocą z surowej transkrypcji całego dnia)?
2. **Baza:** PostgreSQL (polecam) czy Neo4j + Qdrant?
3. **Agenci:** broker powiadomień — tak? Okazje z Pepper.pl (RSS, lista zakupów, prezenty)? Agent giełdowy?
4. **Pliki propozycji:** dodać `newton/` i `wyse/` do repozytorium jako materiał referencyjny (np. `docs/propozycje/v5/`) czy zostawić poza nim?

## 9. Decyzje Przemka (20.12) — wpisane do DESIGN.md v2.41

1. **L1 → L2 na bieżąco** (model ciągły) — wariant A.
2. **L2 → L3, dziennik dnia i przebudowa bazy wiedzy co noc; głęboka przebudowa co miesiąc** dla lepszego łączenia faktów (model nocny; zadanie wznawiane, na CPU może trwać kilka nocy) — pkt 1.8 i 3.3.B.
3. **GraphRAG — tak, w PostgreSQL:** encje, relacje i streszczenia grup encji obok faktów L3, wyszukiwanie po sąsiedztwie w grafie z filtrem zakresu na każdym kroku — pkt 3.3.B, tabele w pkt 4.2. Osobne bazy Neo4j i Qdrant nie są potrzebne.
4. **Agenci i subagenci:** konkretne agenty Przemek doda w trakcie pracy systemu; projekt ma wspólny szkielet z manifestem uprawnień i brokerem powiadomień — nowy pkt 3.3.M.
5. **Pliki `newton/` i `wyse/`** zostają w repozytorium w obecnej strukturze.

Sugestia drugiego agenta, by liczyć wszystko na CPU z zarządzaniem NUMA, jest zgodna z projektem — analiza, przydział NUMA i kryteria zakupu karty graficznej: [cpu-numa.md](cpu-numa.md).
