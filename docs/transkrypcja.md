# Rozpoznawanie mowy (transkrypcja): co wybrać

> Analiza do DESIGN.md v2.27 (17.12). **Wpisane do DESIGN.md v2.28** (pkt 1.8, 3.2 krok 2 i 4, 3.3.A; razem z wariantem B dla GPU). Liczby oznaczone „szac.” to szacunki do sprawdzenia w pomiarach. Wyniki WER podaję za kartami modeli (zbiór FLEURS, polski).

## 0. W skrócie

**Rekomendacja: jedna rodzina modeli NVIDIA (NeMo) na CPU Newtona, uruchamiana przez `sherpa-onnx` (ONNX Runtime, INT8):**

- **Parakeet TDT 0.6B v3 — domyślnie do wszystkiego:** polecenia (po słowie „Alfred” i z „naciśnij i mów”), rozmowy do L1, notatki i wiadomości głosowe. Jest szybki, dodaje interpunkcję i wielkie litery, podaje znaczniki czasu słów i nie dopisuje zdań na ciszy.
- **Canary-1B-v2 — drugie przejście**, tylko dla fragmentów, przy których Parakeet jest niepewny, oraz dla notatek i wiadomości głosowych, jeśli testy pokażą zysk (polski FLEURS: ok. 6,6% WER wobec 7,3%).
- **whisper — tylko do porównania w pomiarach.** GPU dostaje wtedy mały model językowy (wariant B z [optymalizacja.md](optymalizacja.md), rozdz. 7.2).
- **Usługi w chmurze odpadają** (Voxtral 3 od Mistrala, Google, OpenAI, ElevenLabs Scribe): surowy dźwięk nie może opuścić infrastruktury (`STRICT_LOCAL`).

O jakości w domu bardziej niż model decydują mikrofony, pocięcie wypowiedzi i słownik domu (rozdz. 4).

## 1. Gdzie Alfred rozpoznaje mowę

| Zastosowanie | Długość | Ile (szac.) | Co jest ważne |
| :--- | :--- | :--- | :--- |
| Polecenia po słowie „Alfred” i z „naciśnij i mów” | 1–5 s | dziesiątki dziennie | opóźnienie (budżet ok. 0,3 s, W2), nazwy domowe, liczby |
| Rozmowy do L1 | wypowiedzi 1–15 s | 1–4 h mowy dziennie, więcej przy gościach | odporność: dźwięk z daleka, kilka osób, TV, dzieci; brak zmyśleń |
| Notatki głosowe na Signalu | 5 s – 2 min | kilka dziennie | dokładność kwot, liczb i nazw |
| Wiadomości głosowe z czatów | 5 s – kilka min | kilka–kilkanaście dziennie | dokładność; opóźnienie bez znaczenia |

## 2. Modele (lokalnie, po polsku)

| Model | Rozmiar | Polski (FLEURS, WER) | Na Newtonie (szac.) | Uwagi |
| :--- | :--- | :--- | :--- | :--- |
| **Parakeet TDT 0.6B v3** (NVIDIA, CC BY 4.0) | 0,6 mld | ok. 7,3% | CPU, INT8: 0,1–0,4 s na 3-sekundowe polecenie (4–8 rdzeni); godzina mowy to kilka minut pracy kilku rdzeni | 25 języków UE, interpunkcja, znaczniki czasu słów; jako model typu *transducer* nie zmyśla tekstu na ciszy |
| **Canary-1B-v2** (NVIDIA, CC BY 4.0) | 1 mld | ok. 6,6% | CPU: kilka razy wolniejszy od Parakeeta — wystarczy dla drugiego przejścia i nagrań | dekoder generuje tekst token po tokenie |
| Whisper large-v3 / large-v3-turbo (OpenAI, MIT) | 1,55 / 0,8 mld | ok. 8,9% (large-v3) | GPU (whisper.cpp, Vulkan) albo wolno na CPU | słownik można podać w prompcie; potrafi dopisywać zdania na ciszy i w szumie (po polsku słynne *„Napisy stworzone przez społeczność Amara.org”*) |
| Cohere Transcribe (Apache 2.0) | 2 mld | 14 języków, w tym polski; wysoko w rankingach dokładności | CPU: wolniejszy od Canary | kandydat do drugiego przejścia zamiast Canary — do porównania |
| Nemotron 3.5 ASR streaming 0.6B (NVIDIA) | 0,6 mld | według opisu modelu polski jest w niższej grupie jakości | CPU, strumieniowo (fragmenty 80–1120 ms) | wyniki częściowe już w trakcie mówienia; dla polskiego na razie słabszy |
| Omnilingual ASR (Meta) | 0,3–7 mld | dla polskiego bez przewagi | ciężki | nastawiony na języki rzadkie |
| Voxtral 3 (Mistral) | — | polski, podbijanie słów | tylko API w chmurze | odpada (`STRICT_LOCAL`) |

## 3. Proponowany przebieg

1. **Pocięcie wypowiedzi:** Silero VAD i Smart Turn, z marginesem 0,2–0,3 s przed i po wypowiedzi, żeby nie ucinać pierwszej sylaby.
2. **Jeden węzeł na wypowiedź:** najlepszy według odległości od mówiącego i SNR (jak dziś, krok 2 pkt 3).
3. **Pierwsze przejście:** Parakeet TDT 0.6B v3 w `sherpa-onnx` (INT8) na gnieździe 1. Polecenia mają zarezerwowane rdzenie, żeby nie czekały na transkrypcję rozmów.
4. **Słownik domu (F26):** po rozpoznaniu zawsze — dopasowanie przybliżone do imion, urządzeń i produktów. W samym dekoderze — podbijanie słów kluczowych (w NeMo: TurboBias; w `sherpa-onnx` — do sprawdzenia).
5. **Drugie przejście (kaskada):** ten sam fragment przez Canary-1B-v2 (albo Cohere Transcribe — po teście), gdy:
   - pewność słów z dekodera jest niska;
   - w poleceniu nie pasuje żadna encja ze słownika;
   - notatka zawiera liczby albo kwoty.

   Wygrywa wynik z wyższą pewnością i lepszym dopasowaniem do słownika.
6. **Liczby i kwoty:** parser polskich liczebników (reguły), np. „dwieście pięćdziesiąt złotych” → 250 zł; przy notatkach z kwotami Alfred i tak prosi o potwierdzenie.
7. **Kto mówi:** CAM++ albo ECAPA-TDNN (też w `sherpa-onnx`) i HPS. Nakładająca się mowa dostaje oznaczenie „mówca niepewny” (W9).

**Zasoby (szac.):** rozpoznawanie mowy zajmuje średnio 0,5–1,5 rdzenia gniazda 1. GPU nie jest do tego potrzebne. Jeden zestaw narzędzi (`sherpa-onnx`) obsługuje wykrywanie mowy, rozpoznawanie i modele mówców.

## 4. Co waży więcej niż model

- **Mikrofony i ich przetwarzanie:** macierze z kształtowaniem wiązki i usuwaniem echa (XVF3800, Jabra Speak2). Przy dźwięku z daleka to największa różnica w WER.
- **Pocięcie wypowiedzi:** ucięta pierwsza sylaba albo dwie wypowiedzi sklejone w jedną psują wynik każdego modelu.
- **Wybór najlepszego węzła** zamiast rozpoznawania tej samej wypowiedzi kilka razy.
- **Odrzucenie TV i głosu Alfreda** przed rozpoznaniem (krok 2 pkt 5).
- **Słownik domu:** imiona i nazwy urządzeń to najczęstsze błędy w poleceniach.
- **Mowa Romka:** mowę 3-latka każdy model rozpoznaje słabo; dla Alfreda nie jest krytyczna.
- **Rozmowa przy stole:** gdy kilka osób mówi naraz, błędów będzie więcej; oznaczenie niepewności jest ważniejsze niż walka o każde słowo.

## 5. Jak wybrać (pomiar w etapie 0a)

**Decyzja Przemka (17.12):** do porównania używamy archiwalnych nagrań z QNAP-a (QVR Pro: Reolink w salonie i Tapo w pokoju Romka, z dźwiękiem; Dahua nie ma mikrofonu).

- **Zasady:**
  - fragmenty wybiera i eksportuje ręcznie Przemek; tylko z domownikami, bez gości, za zgodą Marty;
  - przetwarzanie lokalnie na Newtonie, poza Alfredem; ani nagrań, ani transkrypcji nie wysyłamy do chmury (także nie poprawiamy ich przez Gemini);
  - wzorcowe transkrypcje: wynik modelu poprawiony ręcznie;
  - nagrania i transkrypcje poza gitem, usuwane po testach (DESIGN.md pkt 1.9, sekcja 6 pkt 19).
- **Ograniczenia:**
  - mikrofony kamer mają węższe pasmo, brak usuwania echa i kompresję, więc wynik jest pesymistyczny dla węzłów audio (Jabra, XVF3800), ale reprezentatywny dla Reolinka i Tapo, które też są źródłami dźwięku Alfreda;
  - w archiwum nie ma poleceń do Alfreda ani notatek z kwotami — te nagrywamy osobno: 100 poleceń i 20 notatek, gdy będzie pierwszy węzeł audio (albo telefon z „naciśnij i mów”);
  - retencja nagrań to ok. 7 dni, więc fragmenty trzeba wyeksportować na bieżąco.
- **Z archiwum:** 30–60 min rozmów przy stole, w kuchni i przy włączonym TV oraz fragmenty z pokoju Romka.
- **Publiczne polskie zbiory dla porównania:** BIGOS i PELCRA (Polish ASR Leaderboard).
- **Co mierzymy:** WER ogółem i osobno dla nazw domowych (imiona, urządzenia), poprawność liczb i kwot, opóźnienie i obciążenie CPU na Newtonie, zmyślenia na ciszy i przy TV.
- **Kryteria:**
  - polecenia — WER najwyżej 10% (W3) i najwyżej 0,3 s na rozpoznanie;
  - rozmowy — najniższy WER przy średnio najwyżej 2 rdzeniach;
  - notatki — wszystkie kwoty poprawne po kontroli i potwierdzeniu.

## 6. Później

- **Nowa karta graficzna (np. RTX 3090 24 GB albo RTX 5060 Ti 16 GB, pkt 3.3.A i [gpu.md](gpu.md)):** te same modele na CUDA działają wielokrotnie szybciej; wtedy Canary albo Cohere mogą być pierwszym przejściem.
- **Dostrojenie na nagraniach domowników** (NeMo, kilka godzin nagrań z poprawionym tekstem) — tylko jeśli w domu WER jest wyraźnie gorszy niż na zbiorach publicznych, i tylko za zgodą.
- **Model strumieniowy** (np. Nemotron), gdy polski będzie w wyższej grupie jakości — dla przerywania Alfreda w pół zdania (U9) i jeszcze krótszych odpowiedzi.

## 7. Zmiany w DESIGN.md (wpisane w v2.28)

- **Pkt 3.2, krok 2 pkt 6:** Parakeet do wszystkich zastosowań, Canary jako drugie przejście, whisper tylko do porównania; `sherpa-onnx`.
- **Pkt 1.8 (ścieżka krytyczna, pkt 2):** rozpoznanie polecenia na CPU z zarezerwowanymi rdzeniami zamiast na GPU.
- **Pkt 3.3.A:** gniazdo 1 — Parakeet i Canary; GPU — wariant B.
- **Sekcja 6:** nowy punkt „Rozpoznawanie mowy” (pomiar według rozdz. 5); powiązane pkt 3 i 17.

## 8. Pytania

1. ~~Wpis do DESIGN.md z wariantem B~~ — tak (v2.28).
2. ~~Nagrania testowe~~ — archiwalne nagrania z QNAP-a (rozdz. 5).
