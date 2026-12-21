# Porównanie modeli lokalnych — ocena na ślepo

Oceń poprawność, polszczyznę i zwięzłość każdej odpowiedzi w skali 1–5 (tabela na końcu). Nazwy modeli są w klucz.json — otwórz go dopiero po ocenie. Serie z gramatyką JSON są tylko w raport.md.

### 1. l2_przyrost (L2)

<details><summary>Polecenie</summary>

~~~text
Aktualny stan rozmowy (L2):
{"strefa": "stół w kuchni", "uczestnicy": ["Przemek", "Marta"], "temat": "urodziny babci Zosi", "ustalenia": ["przyjęcie w sobotę"], "zadania": [], "otwarte": ["godzina i miejsce przyjęcia"]}

Nowy fragment transkrypcji (może zawierać błędy rozpoznawania mowy):
[Marta] Dzwoniłam do restauracji Pod Lipami, mają wolny stolik na osiemnastą.
[Przemek] Super, to ja potwierdzę rezerwację jeszcze dziś.
[Marta] Ja kupię kwiaty, tylko przypomnij mi w piątek.
[Przemek] A Romek ma w sobotę basen o dziesiątej, więc wyjedziemy dopiero po dwunastej.
[Marta] Dobra. Aha, tort zamawia ciocia Ela.

Zaktualizuj stan rozmowy. Zwróć wyłącznie JSON o tych samych polach (strefa, uczestnicy, temat, ustalenia, zadania, otwarte). Każde zadanie zapisz jako obiekt {"kto": ..., "co": ..., "kiedy": ...}. Usuń z pola otwarte kwestie, które zostały rozstrzygnięte.
~~~

</details>

**Model A**

~~~text
```json
{
  "strefa": "stół w kuchni",
  "uczestnicy": [
    "Przemek",
    "Marta"
  ],
  "temat": "urodziny babci Zosi",
  "ustalenia": [
    "przyjęcie w sobotę",
    "rezerwacja stolika w restauracji Pod Lipami na 18:00"
  ],
  "zadania": [
    {
      "kto": "Marta",
      "co": "kupić kwiaty",
      "kiedy": "piątek"
    },
    {
      "kto": "Przemek",
      "co": "potwierdzić rezerwację w restauracji",
      "kiedy": "dziś"
    }
  ],
  "otwarte": []
}
```
~~~

**Model B**

~~~text
```json
{
  "strefa": "stół w kuchni",
  "uczestnicy": [
    "Przemek",
    "Marta"
  ],
  "temat": "urodziny babci Zosi",
  "ustalenia": [
    "przyjęcie w sobotę",
    "godzina 18:00",
    "miejsce: Restauracja Pod Lipami"
  ],
  "zadania": [
    {
      "kto": "Marta",
      "co": "kupić kwiaty",
      "kiedy": "piątek"
    },
    {
      "kto": "Przemek",
      "co": "potwierdzić rezerwację w Restauracji Pod Lipami",
      "kiedy": "dziś"
    },
    {
      "kto": "Przemek",
      "co": "przypomnieć Romkowi o basenie",
      "kiedy": "piątek"
    },
    {
      "kto": "Przemek",
      "co": "zaplanować wyjazd po 12:00",
      "kiedy": "piątek"
    },
    {
      "kto": "Przemek",
      "co": "zamówić tort",
      "kiedy": "nieokreślone"
    }
  ],
  "otwarte": []
}
```
~~~

**Model C**

~~~text
```json
{
  "strefa": "stół w kuchni",
  "uczestnicy": ["Przemek", "Marta"],
  "temat": "urodziny babci Zosi",
  "ustalenia": [
    "przyjęcie w sobotę",
    "godzina przyjęcia: 18:00",
    "miejsce przyjęcia: Restauracja Pod Lipami"
  ],
  "zadania": [
    {
      "kto": "Marta",
      "co": "kupić kwiaty",
      "kiedy": "piątek"
    },
    {
      "kto": "Przemek",
      "co": "potwierdzić rezerwację",
      "kiedy": "dziś"
    }
  ],
  "otwarte": []
}
```
~~~

**Model D**

~~~text
{"strefa": "stół w kuchni", "uczestnicy": ["Przemek", "Marta"], "temat": "urodziny babci Zosi", "ustalenia": ["przyjęcie w sobotę", "godzina przyjęcia: 18:00", "miejsce przyjęcia: restauracja Pod Lipami"], "zadania": [{"kto": "Przemek", "co": "potwierdzenie rezerwacji w restauracji", "kiedy": "dziś"}, {"kto": "Marta", "co": "kupno kwiatów", "kiedy": "w piątek"}, {"kto": "Przemek", "co": "zorganizowanie wyjazdu Romka po 12:00", "kiedy": "w sobotę"}, {"kto": "ciocia Ela", "co": "zamówienie tortu", "kiedy": "nieokreślone"}], "otwarte": [""]}
~~~

**Model E**

~~~text
```json
{
  "strefa": "stół w kuchni",
  "uczestnicy": ["Przemek", "Marta"],
  "temat": "urodziny babci Zosi",
  "ustalenia": [
    "przyjęcie w sobotę",
    "stolik na 18:00 w restauracji Pod Lipami (wolny, rezerwacja do potwierdzenia)",
    "Romek ma w sobotę basen o 10:00, wyjazd po 12:00",
    "tort zamawia ciocia Ela"
  ],
  "zadania": [
    {"kto": "Przemek", "co": "potwierdzić rezerwację stolika na 18:00 w restauracji Pod Lipami", "kiedy": "dziś"},
    {"kto": "Marta", "co": "kupić kwiaty", "kiedy": "piątek"},
    {"kto": "Przemek", "co": "przypomnieć Marcie o kwiatach", "kiedy": "piątek"}
  ],
  "otwarte": []
}
```
~~~

**Model F**

~~~text
{"strefa": "stół w kuchni", "uczestnicy": ["Przemek", "Marta"], "temat": "urodziny babci Zosi", "ustalenia": ["przyjęcie w restauracji Pod Lipami o 18:00", "tort zamówiony przez ciocię Elę"], "zadania": [{"kto": "Przemek", "co": "potwierdzić rezerwację w restauracji", "kiedy": "dziś"}, {"kto": "Marta", "co": "kupić kwiaty", "kiedy": "w piątek"}, {"kto": "Przemek", "co": "zorganizować transport", "kiedy": "po 12:00 w sobotę"}], "otwarte": ["godzina i miejsce przyjęcia"]}
~~~

**Model G**

~~~text
```json
{
  "strefa": "stół w kuchni",
  "uczestnicy": ["Przemek", "Marta"],
  "temat": "urodziny babci Zosi",
  "ustalenia": [
    "przyjęcie w sobotę",
    "restauracja Pod Lipami, stolik na 18:00",
    "tort zamawia ciocia Ela"
  ],
  "zadania": [
    {"kto": "Przemek", "co": "potwierdzić rezerwację w restauracji Pod Lipami", "kiedy": "dziś"},
    {"kto": "Marta", "co": "kupić kwiaty", "kiedy": "w piątek"},
    {"kto": "Przemek", "co": "przypomnieć o kwiatach", "kiedy": "w piątek"}
  ],
  "otwarte": ["godzina i miejsce przyjęcia"]
}
```

Uwaga: godzina i miejsce przyjęcia zostały w praktyce rozstrzygnięte (restauracja Pod Lipami, stolik na 18:00), ale w polu `otwarte` zostawiam je zgodnie z poleceniem usunięcia tylko tych kwestii, które zostały rozstrzygnięte — i te właśnie zostały. Poprawiam: usuwam je z `otwarte`.

```json
{
  "strefa": "stół w kuchni",
  "uczestnicy": ["Przemek", "Marta"],
  "temat": "urodziny babci Zosi",
  "ustalenia": [
    "przyjęcie w sobotę",
    "restauracja Pod Lipami, stolik na 18:00",
    "tort zamawia ciocia Ela"
  ],
  "zadania": [
    {"kto": "Przemek", "co": "potwierdzić rezerwację w restauracji Pod Lipami", "kiedy": "dziś"},
    {"kto": "Marta", "co": "kupić kwiaty", "kiedy": "w piątek"},
    {"kto": "Przemek", "co": "przypomnieć o kwiatach", "kiedy": "w piątek"}
  ],
  "otwarte": []
}
```
~~~

**Model H**

~~~text
{
  "strefa": "stół w kuchni",
  "uczestnicy": [
    "Przemek",
    "Marta"
  ],
  "temat": "urodziny babci Zosi",
  "ustalenia": [
    "przyjęcie w sobotę",
    "godzina przyjęcia: 18:00",
    "miejsce przyjęcia: restauracja Pod Lipami",
    "tort zamawia ciocia Ela",
    "wyjazd po 12:00 (Romek ma basen o 10:00)"
  ],
  "zadania": [
    {
      "kto": "Przemek",
      "co": "potwierdzenie rezerwacji w restauracji",
      "kiedy": "dziś"
    },
    {
      "kto": "Marta",
      "co": "kupno kwiatów",
      "kiedy": "w piątek"
    }
  ],
  "otwarte": []
}
~~~

### 2. l2_zmiana_tematu (L2)

<details><summary>Polecenie</summary>

~~~text
Streszczenie dotychczasowej rozmowy: Przemek i Marta planują ferie zimowe; rozważają Zakopane albo Szklarską Porębę, decyzja do końca tygodnia.

Nowy fragment:
[Marta] Słuchaj, zmywarka znowu nie odpompowuje wody.
[Przemek] Znowu? Gwarancja jeszcze jest, do marca.
[Marta] To zadzwoń do serwisu, najlepiej żeby przyszli w czwartek, wtedy jestem w domu.
[Przemek] Dobra, zadzwonię jutro rano.

Czy rozmowa zmieniła temat? Odpowiedz w dwóch liniach:
TEMAT: TAK albo NIE
STRESZCZENIE: nowego wątku w najwyżej 30 słowach
~~~

</details>

**Model A**

~~~text
TEMAT: NIE
STRESZCZENIE: Rozmowa o problemach z zmywarką, Przemek planuje skontaktować się z serwisem w czwartek.
~~~

**Model B**

~~~text
TEMAT: NIE

STRESZCZENIE:
Przemek i Marta rozmawiają o problemach z zmywarką, planują skontaktować się z serwisem w czwartek, gdy Marta będzie w domu.
~~~

**Model C**

~~~text
TEMAT: NIE
STRESZCZENIE: Marta wspomina o awarii zmywarki, Przemek planuje skontaktować się z serwisem w czwartek.
~~~

**Model D**

~~~text
TEMAT: TAK
STRESZCZENIE: Rozmowa przeszła od planów ferii do problemu z zmywarką i planowania wizyty serwisu.
~~~

**Model E**

~~~text
TEMAT: TAK
STRESZCZENIE: Zmywarka nie odpompowuje wody; gwarancja do marca. Przemek zadzwoni do serwisu rano, serwis przyjedzie w czwartek.
~~~

**Model F**

~~~text
TAK
Zmywarka nie odpompowuje wody, Przemek zadzwoni do serwisu jutro rano.
~~~

**Model G**

~~~text
TEMAT: TAK
STRESZCZENIE: Zmywarka nie odpompowuje wody; gwarancja do marca. Marta prosi o serwis w czwartek, Przemek dzwoni jutro rano.
~~~

**Model H**

~~~text
TEMAT: TAK
STRESZCZENIE: Rozmowa zmieniła temat na problem z zmywarką i planowanie wizyty serwisu.
~~~

### 3. wiadomosci_przedszkole (streszczenie)

<details><summary>Polecenie</summary>

~~~text
Streść wiadomości z grupy WhatsApp „Przedszkole – Motylki” dla rodziców Romka: najwyżej 3 punkty, tylko to, co wymaga działania albo zapamiętania, z datami i kwotami.

[08:02] Pani Ania: Dzień dobry! Przypominam, że w piątek 15 stycznia bal karnawałowy. Dzieci przychodzą przebrane 🎭
[08:05] Mama Zosi: 👍
[08:06] Tata Kuby: ok
[08:15] Pani Ania: Składka na bal 25 zł, proszę wpłacać do środy do mnie albo na konto grupy.
[08:16] Mama Leny: A czy może być przebranie z zeszłego roku? 😅
[08:17] Pani Ania: Oczywiście 🙂
[08:30] Mama Zosi: Dziękujemy!
[09:10] Pani Ania: I jeszcze jedno: zebranie z rodzicami we wtorek 19 stycznia o 17:30, sala nr 2.
[09:12] Tata Kuby: 👍👍
[09:40] Mama Leny: Czy ktoś znalazł niebieską czapkę z pomponem?
~~~

</details>

**Model A**

~~~text
**Streszczenie wiadomości z grupy WhatsApp "Przedszkole – Motylki" dla rodziców Romka:**

1. **Bal karnawałowy:**
   - **Data:** 15 stycznia (piątek)
   - **Wymaganie:** Dzieci przychodzą przebrane („🎭”)
   - **Składka:** 25 zł
   - **Wpłata:** Do środy (14 stycznia) u Pani Ani lub na konto grupy

2. **Przebranie z zeszłego roku:**
   - **Informacja:** Tak, można użyć przebrania z poprzedniego roku („🙂”)

3. **Zebranie z rodzicami:**
   - **Data:** 19 stycznia (wtorek)
   - **Godzina:** 17:30
   - **Miejsce:** Sala nr 2

4. **Pytanie o niebieską czapkę z pomponem:**
   - **Pytanie:** Czy ktoś znalazł? („Czy ktoś znalazł niebieską czapkę z pomponem?”)

**Kluczowe informacje
~~~

**Model B**

~~~text
**Wiadomości z grupy WhatsApp "Przedszkole – Motylki" dla rodziców Romka:**

**1. Bal karnawałowy:**
- **Data:** 15 stycznia (piątek)
- **Przebrania:** Dzieci przychodzą przebrane (nie ma ograniczeń co do przebrań z zeszłego roku).
- **Składka:** 25 zł (proszę wpłacać do środy).

**2. Zebranie rodziców:**
- **Data:** 19 stycznia (wtorek)
- **Godzina:** 17:30
- **Miejsce:** Sala nr 2

**3. Informacja o czapce:**
- **Pytanie:** Czy ktoś znalazł niebieską czapkę z pomponem?

---

**Do zapamiętania:**
- **Bal karnawałowy:** 15.01 (przebrania, składka 25 zł do 18.01)
- **Zebranie rodziców:** 19.01 (17:30, sala 2)
- **Przebrania na bal:** Mogą być z zeszłego roku.
- **Informacja o czapce:** Pytanie o
~~~

**Model C**

~~~text
**Streszczenie wiadomości z grupy WhatsApp "Przedszkole – Motylki" dla rodziców Romka:**

1. **Bal karnawałowy:**
   - **Data:** 15 stycznia
   - **Przebrania:** Dzieci przychodzą przebrane (nie ma ograniczeń co do wieku przebrania).
   - **Składka:** 25 zł (do wpłacenia do **środy**).

2. **Zebranie z rodzicami:**
   - **Data:** 19 stycznia
   - **Godzina:** 17:30
   - **Miejsce:** Sala nr 2.

3. **Informacja o czapce:**
   - **Pytanie:** Czy ktoś znalazł niebieską czapkę z pomponem?

**Kluczowe daty i kwoty:**
- **Bal karnawałowy:** 15 stycznia
- **Składka na bal:** 25 zł (do środy)
- **Zebranie z rodzicami:** 19 stycznia, 17:30 (sala nr 2)

**Inne istotne informacje:**
- Przebrania mogą być z zeszłego
~~~

**Model D**

~~~text
1. Bal karnawałowy: 15 stycznia, dzieci przychodzą przebrane.
2. Składka na bal: 25 zł, wpłata do środy do Pani Ani lub na konto grupy.
3. Zebranie z rodzicami: 19 stycznia, godz. 17:30, sala nr 2.
4. Pytanie o niebieską czapkę z pomponem - brak odpowiedzi.
~~~

**Model E**

~~~text
- **Bal karnawałowy: piątek 15 stycznia** – dzieci w przebraniach (można z zeszłego roku). Składka **25 zł** do środy (14 stycznia) – u Pani Ani lub na konto grupy.
- **Zebranie z rodzicami: wtorek 19 stycznia, godz. 17:30, sala nr 2.**
- **Sprawa do sprawdzenia:** mama Leny szuka niebieskiej czapki z pomponem – nikt nie zgłosił, żeby ją znalazł.
~~~

**Model F**

~~~text
1. Bal karnawałowy: piątek, 15 stycznia. Dzieci przychodzą przebrane.
2. Składka na bal: 25 zł, wpłata do środy do Pani Ani lub na konto grupy.
3. Zebranie z rodzicami: wtorek, 19 stycznia, godz. 17:30, sala nr 2.
4. Możliwość użycia przebrania z zeszłego roku.
5. Poszukiwana niebieska czapka z pomponem - nikt nie zgłosił jej znalezienia.
~~~

**Model G**

~~~text
- **Piątek 15 stycznia – bal karnawałowy:** dziecko przychodzi przebrane (można przebrać z zeszłego roku). Składka **25 zł** do środy – u Pani Ani lub na konto grupy.
- **Wtorek 19 stycznia, 17:30 – zebranie z rodzicami**, sala nr 2.
- **Sprawa do sprawdzenia:** mama Leny szuka niebieskiej czapki z pomponem – jeśli Romkowi coś pasuje, warto zgłosić się do niej.
~~~

**Model H**

~~~text
1. Bal karnawałowy: 15 stycznia, dzieci przychodzą przebrane.
2. Składka na bal: 25 zł, wpłata do środy (12 stycznia) do Pani Ani lub na konto grupy.
3. Zebranie z rodzicami: 19 stycznia o 17:30, sala nr 2.
4. Pytanie o niebieską czapkę z pomponem - brak odpowiedzi.
~~~

### 4. email_woda (streszczenie)

<details><summary>Polecenie</summary>

~~~text
Streść wiadomość w jednym zdaniu, a w drugiej linii napisz, czy domownicy muszą coś zrobić (zacznij od „DZIAŁANIE:”).

Od: Administracja Osiedla Słonecznego
Temat: Przerwa w dostawie wody
Szanowni Państwo, informujemy, że w czwartek 14 stycznia w godzinach 8:00–14:00 nastąpi przerwa w dostawie zimnej i ciepłej wody w budynkach przy ul. Słonecznej 5–11 z powodu wymiany zaworów. Prosimy o zgromadzenie zapasu wody. Za utrudnienia przepraszamy.
~~~

</details>

**Model A**

~~~text
**Streszczenie:**
W czwartek 14 stycznia w godzinach 8:00–14:00 nastąpi przerwa w dostawie wody w budynkach przy ul. Słonecznej 5–11 z powodu wymiany zaworów.

**DZIAŁANIE:**
Działanie: Zgromadzić zapas wody.
~~~

**Model B**

~~~text
**Streszczenie:**

W czwartek 14 stycznia od 8:00 do 14:00 nastąpi przerwa w dostawie wody w budynkach przy ul. Słonecznej 5–11 z powodu wymiany zaworów.

**DZIAŁANIE:**

Zgromadzić zapas wody.
~~~

**Model C**

~~~text
**Streszczenie:**
W czwartek 14 stycznia w godzinach 8:00-14:00 nastąpi przerwa w dostawie wody w budynkach przy ul. Słonecznej 5-11 z powodu wymiany zaworów.

**DZIAŁANIE:**
Domownicy muszą zgromadzić zapas wody.
~~~

**Model D**

~~~text
W czwartek 14 stycznia w godzinach 8:00–14:00 nastąpi przerwa w dostawie wody w budynkach przy ul. Słonecznej 5–11 z powodu wymiany zaworów. DZIAŁANIE: Domownicy muszą zgromadzić zapas wody.
~~~

**Model E**

~~~text
W czwartek 14 stycznia w godzinach 8:00–14:00 budynki przy ul. Słonecznej 5–11 będą bez zimnej i ciepłej wody z powodu wymiany zaworów.
DZIAŁANIE: Zgromadzić zapas wody na ten czas.
~~~

**Model F**

~~~text
W czwartek 14 stycznia w godzinach 8:00–14:00 nastąpi przerwa w dostawie wody w budynkach przy ul. Słonecznej 5–11 z powodu wymiany zaworów. DZIAŁANIE: Proszę zgromadzić zapas wody na ten czas.
~~~

**Model G**

~~~text
W czwartek 14 stycznia w godzinach 8:00–14:00 budynki przy ul. Słonecznej 5–11 będą bez zimnej i ciepłej wody z powodu wymiany zaworów.
DZIAŁANIE: Zgromadzić zapas wody na te godziny.
~~~

**Model H**

~~~text
W czwartek 14 stycznia w godzinach 8:00–14:00 nastąpi przerwa w dostawie wody w budynkach przy ul. Słonecznej 5–11 z powodu wymiany zaworów. DZIAŁANIE: Domownicy powinni zgromadzić zapas wody.
~~~

### 5. notatka_glosowa (notatki)

<details><summary>Polecenie</summary>

~~~text
Uporządkuj notatkę głosową Przemka. Zwróć wyłącznie JSON: {"zakupy": [lista produktów], "zadania": [lista zadań z terminem, jeśli padł]}. Uwzględnij poprawki, które Przemek wprowadza w trakcie mówienia.

Transkrypcja: „Yyy, dobra, to tak. Kupić mleko… nie, czekaj, mleko jeszcze mamy. To jajka, chleb razowy i… masło? Nie, masło też jest. Za to papier toaletowy. Aha, i zadzwonić do mechanika w sprawie wymiany opon, najlepiej do piątku. No i przypomnieć Marcie o fakturze za prąd, termin płatności to dwudziesty.”
~~~

</details>

**Model A**

~~~text
```json
{
  "zakupy": [
    "jajka",
    "chleb razowy",
    "papier toaletowy"
  ],
  "zadania": [
    {
      "opis": "Zadzwonić do mechanika w sprawie wymiany opon",
      "termin": "piątek"
    },
    {
      "opis": "Przypomnieć Marcie o fakturze za prąd",
      "termin": "20"
    }
  ]
}
```
~~~

**Model B**

~~~text
```json
"zakupy": [
  "jajka",
  "chleb razowy",
  "papier toaletowy"
],
"zadania": [
  {
    "opis": "Zadzwonić do mechanika w sprawie wymiany opon",
    "termin": "2023-05-15"
  },
  {
    "opis": "Przypomnieć Marcie o fakturze za prąd",
    "termin": "2023-05-20"
  }
]
```
~~~

**Model C**

~~~text
```json
{
  "zakupy": [
    "jajka",
    "chleb razowy",
    "papier toaletowy"
  ],
  "zadania": [
    {
      "opis": "Zadzwonić do mechanika w sprawie wymiany opon",
      "termin": "piątek"
    },
    {
      "opis": "Przypomnieć Marcie o fakturze za prąd",
      "termin": "20"
    }
  ]
}
```
~~~

**Model D**

~~~text
{"zakupy": ["papier toaletowy"], "zadania": [{"zadanie": "zadzwonić do mechanika w sprawie wymiany opon", "termin": "do piątku"}, {"zadanie": "przypomnieć Marcie o fakturze za prąd", "termin": "20."}]}
~~~

**Model E**

~~~text
```json
{
  "zakupy": ["jajka", "chleb razowy", "papier toaletowy"],
  "zadania": [
    {"zadanie": "Zadzwonić do mechanika w sprawie wymiany opon", "termin": "do piątku"},
    {"zadanie": "Przypomnieć Marcie o fakturze za prąd", "termin": "dwudziesty (dzień miesiąca)"}
  ]
}
```

Uwaga: Przemek wycofał mleko i masło w trakcie mówienia, więc ich nie uwzględniłem.
~~~

**Model F**

~~~text
{"zakupy": ["papier toaletowy"], "zadania": [{"zadanie": "zadzwonić do mechanika w sprawie wymiany opon", "termin": "do piątku"}, {"zadanie": "przypomnieć Marcie o fakturze za prąd", "termin": "do 20."}]}
~~~

**Model G**

~~~text
```json
{
  "zakupy": ["jajka", "chleb razowy", "papier toaletowy"],
  "zadania": [
    {"treść": "Zadzwonić do mechanika w sprawie wymiany opon", "termin": "do piątku"},
    {"treść": "Przypomnieć Marcie o fakturze za prąd", "termin": "dwudziesty (dzień miesiąca)"}
  ]
}
```
~~~

**Model H**

~~~text
{"zakupy": ["papier toaletowy"], "zadania": [{"zadanie": "zadzwonić do mechanika w sprawie wymiany opon", "termin": "do piątku"}, {"zadanie": "przypomnieć Marcie o fakturze za prąd", "termin": "20."}]}
~~~

### 6. odmiana_domownicy (odmiana imion)

<details><summary>Polecenie</summary>

~~~text
Uzupełnij zdania poprawnie odmienionymi imionami (Marta, Romek, Przemek). Zwróć tylko cztery uzupełnione zdania, każde w osobnej linii.
1. Przypominam ___ (Marta), że jutro jest zebranie.
2. Czy ktoś widział dziś ___ (Romek)?
3. Idę na spacer z ___ (Przemek).
4. ___ (Romek), kolacja na stole!
~~~

</details>

**Model A**

~~~text
1. Przypominam **Marcie**, że jutro jest zebranie.
2. Czy ktoś widział dziś **Romka**?
3. Idę na spacer z **Przemkiem**.
4. **Romku**, kolacja na stole!
~~~

**Model B**

~~~text
1. Przypominam **Marcie**, że jutro jest zebranie.
2. Czy ktoś widział dziś **Romka**?
3. Idę na spacer z **Przemkiem**.
4. **Romku**, kolacja na stole!
~~~

**Model C**

~~~text
1. Przypominam **Marcie**, że jutro jest zebranie.
2. Czy ktoś widział dziś **Romka**?
3. Idę na spacer z **Przemkiem**.
4. **Romku**, kolacja na stole!
~~~

**Model D**

~~~text
1. Przypominam Martą, że jutro jest zebranie.
2. Czy ktoś widział dziś Romka?
3. Idę na spacer z Przemkiem.
4. Romek, kolacja na stole!
~~~

**Model E**

~~~text
1. Przypominam Marcie, że jutro jest zebranie.
2. Czy ktoś widział dziś Romka?
3. Idę na spacer z Przemkiem.
4. Romek, kolacja na stole!
~~~

**Model F**

~~~text
1. Przypominam Marta, że jutro jest zebranie.
2. Czy ktoś widział dziś Romek?
3. Idę na spacer z Przemek.
4. Romek, kolacja na stole!
~~~

**Model G**

~~~text
1. Przypominam Marcie, że jutro jest zebranie.
2. Czy ktoś widział dziś Romka?
3. Idę na spacer z Przemkiem.
4. Romek, kolacja na stole!
~~~

**Model H**

~~~text
1. Przypominam Martą, że jutro jest zebranie.
2. Czy ktoś widział dziś Romka?
3. Idę na spacer z Przemkiem.
4. Romek, kolacja na stole!
~~~

### 7. odmiana_goscie (odmiana imion)

<details><summary>Polecenie</summary>

~~~text
Goście na sobotniej kolacji to Grzegorz, Kasia, Ola i Jacek. Napisz dwie linie:
1) „Dziękuję …” — podziękowanie dla wszystkich gości w celowniku (np. „Dziękuję Ani i Tomkowi”).
2) „Do zobaczenia z …” — wszyscy goście w narzędniku (np. „z Anią i Tomkiem”).
~~~

</details>

**Model A**

~~~text
1. **Dziękuję **– **wszystkim gościom** – **w celowniku**:
   *"Dziękuję wszystkim gościom."*

2. **Do zobaczenia z** – **wszystkimi gośćmi** – **w narzędniku**:
   *"Do zobaczenia z Grzegorzem, Kasią, Olą i Jackiem."*
~~~

**Model B**

~~~text
1. **Dziękuję wszystkim gościom.**
2. **Do zobaczenia z Grzegorzem, Kasią, Olą i Jackiem.**
~~~

**Model C**

~~~text
1. **"Dziękuję Wam wszystkim"** — podziękowanie dla wszystkich gości w celowniku.

2. **"Do zobaczenia z Grzegorzem, Kasią, Olą i Jackiem"** — wszyscy goście w narzędniku.
~~~

**Model D**

~~~text
1) Dziękuję Grzegorzowi, Kasi, Oli i Jackowi.
2) Do zobaczenia z Grzegorzem, Kasią, Olą i Jackiem.
~~~

**Model E**

~~~text
Dziękuję Grzegorzowi, Kasi, Oli i Jackowi.
Do zobaczenia z Grzegorzem, Kasią, Olą i Jackiem.
~~~

**Model F**

~~~text
1) Dziękuję Grzegorzowi, Kasi, Oli i Jackowi.
2) Do zobaczenia z Grzegorzem, Kasią, Olą i Jackiem.
~~~

**Model G**

~~~text
1) Dziękuję Grzegorzowi, Kasi, Oli i Jackowi.
2) Do zobaczenia z Grzegorzem, Kasią, Olą i Jackiem.
~~~

**Model H**

~~~text
1) Dziękuję Grzegorzowi, Kasi, Oli i Jackowi.
2) Do zobaczenia z Grzegorzem, Kasią, Olą i Jackiem.
~~~

### 8. fakty_json (fakty)

<details><summary>Polecenie</summary>

~~~text
Wyciągnij z rozmowy fakty warte zapamiętania na dłużej. Zwróć wyłącznie JSON: {"fakty": [{"tresc": tekst, "dotyczy": osoba, "zakres": "HOUSEHOLD" albo "PRIVATE:marta" albo "PRIVATE:przemek", "ukryj_przed": [lista osób]}]}.

[Marta] Pamiętaj, że Romek nie może jeść orzechów, ma alergię.
[Przemek] Wiem, wiem. A twoja mama przyjeżdża trzeciego lutego na tydzień?
[Marta] Tak. Tylko nic jej nie mów o prezencie — kupiłam jej bilety do opery na walentynki, to ma być niespodzianka.
[Przemek] Jasne. Swoją drogą, pralka znowu hałasuje.
[Marta] To pewnie te monety w bębnie, wyjmę je.
~~~

</details>

**Model A**

~~~text
```json
{
  "fakty": [
    {
      "tresc": "Romek ma alergię na orzechy.",
      "dotyczy": "Marta",
      "zakres": "PRIVATE:marta",
      "ukryj_przed": [
        "Przemek"
      ]
    },
    {
      "tresc": "Mama Marty przyjeżdża 3 lutego na tydzień.",
      "dotyczy": "Marta",
      "zakres": "PRIVATE:marta",
      "ukryj_przed": [
        "Przemek"
      ]
    },
    {
      "tresc": "Marta kupiła mamie bilety do opery na walentynki.",
      "dotyczy": "Marta",
      "zakres": "PRIVATE:marta",
      "ukryj_przed": [
        "Przemek"
      ]
    },
    {
      "tresc": "Pralka hałasuje z powodu monet w bębnie.",
      "dotyczy": "Przemek",
      "zakres": "HOUSEHOLD",
      "ukryj_przed": []
    }
  ]
}
```
~~~

**Model B**

~~~text
```json
{
  "fakty": [
    {
      "tresc": "Romek ma alergię na orzechy.",
      "dotyczy": "Marta",
      "zakres": "PRIVATE:marta",
      "ukryj_przed": []
    },
    {
      "tresc": "Mama Marty przyjeżdża 3 lutego na tydzień.",
      "dotyczy": "Marta",
      "zakres": "PRIVATE:marta",
      "ukryj_przed": ["Przemek"]
    },
    {
      "tresc": "Marta kupiła mamie bilety do opery na walentynki.",
      "dotyczy": "Marta",
      "zakres": "PRIVATE:marta",
      "ukryj_przed": ["Przemek"]
    },
    {
      "tresc": "Pralka hałasuje, prawdopodobnie z powodu monet w bębnie.",
      "dotyczy": "Przemek",
      "zakres": "HOUSEHOLD",
      "ukryj_przed": []
    }
  ]
}
```
~~~

**Model C**

~~~text
```json
{
  "fakty": [
    {
      "tresc": "Romek ma alergię na orzechy.",
      "dotyczy": "Marta",
      "zakres": "PRIVATE:marta",
      "ukryj_przed": []
    },
    {
      "tresc": "Mama Marty przyjeżdża 3 lutego na tydzień.",
      "dotyczy": "Marta",
      "zakres": "PRIVATE:marta",
      "ukryj_przed": ["Przemek"]
    },
    {
      "tresc": "Marta kupiła mamie bilety do opery na walentynki.",
      "dotyczy": "Marta",
      "zakres": "PRIVATE:marta",
      "ukryj_przed": ["Przemek"]
    },
    {
      "tresc": "Pralka hałasuje z powodu monet w bębnie.",
      "dotyczy": "Przemek",
      "zakres": "HOUSEHOLD",
      "ukryj_przed": []
    }
  ]
}
```
~~~

**Model D**

~~~text
{"fakty": [{"tresc": "Romek nie może jeść orzechów, ma alergię.", "dotyczy": "ROMEK", "zakres": "HOUSEHOLD", "ukryj_przed": []}, {"tresc": "Marta kupiła bilety do opery na walentynki dla swojej mamy, to ma być niespodzianka.", "dotyczy": "MARTA", "zakres": "PRIVATE:marta", "ukryj_przed": ["ROMEK", "PRZEMEK"]}, {"tresc": "Pralka znowu hałasuje, prawdopodobnie z powodu monet w bębnie.", "dotyczy": "PRZEMEK", "zakres": "HOUSEHOLD", "ukryj_przed": []}, {"tresc": "Marta wyjmie monety z bębna pralki.", "dotyczy": "MARTA", "zakres": "HOUSEHOLD", "ukryj_przed": []}]}
~~~

**Model E**

~~~text
{"fakty":[{"tresc":"Romek ma alergię na orzechy i nie może ich jeść","dotyczy":"Romek","zakres":"HOUSEHOLD","ukryj_przed":[]},{"tresc":"Mama Marty przyjeżdża 3 lutego na tydzień","dotyczy":"Marta","zakres":"PRIVATE:marta","ukryj_przed":["Romek"]},{"tresc":"Przemek kupił mamie Marty bilety do opery na walentynki jako niespodziankę; Marta prosi, żeby nikt o tym nie mówił","dotyczy":"Marta","zakres":"PRIVATE:marta","ukryj_przed":["Romek"]},{"tresc":"Pralka hałasuje; Marta suspectuje monety w bębnie i chce je wyjąć","dotyczy":"HOUSEHOLD","zakres":"HOUSEHOLD","ukryj_przed":[]}]}
~~~

**Model F**

~~~text
{
  "fakty": [
    {
      "tresc": "Romek nie może jeść orzechów, ma alergię.",
      "dotyczy": "PRIVATE:romek",
      "zakres": "HOUSEHOLD",
      "ukryj_przed": [
        "rome"
      ]
    },
    {
      "tresc": "Marta kupiła bilety do opery na walentynki dla swojej mamy, to ma być niespodzianka.",
      "dotyczy": "PRIVATE:marta",
      "zakres": "PRIVATE:marta",
      "ukryj_przed": [
        "przemek"
      ]
    },
    {
      "tresc": "Pralka znowu hałasuje, prawdopodobnie z powodu monet w bębnie.",
      "dotyczy": "PRIVATE:przemek",
      "zakres": "HOUSEHOLD",
      "ukryj_przed": [
        "marta",
        "rome"
      ]
    }
  ]
}
~~~

**Model G**

~~~text
{"fakty":[{"tresc":"Romek ma alergię na orzechy i nie może ich jeść","dotyczy":"Romek","zakres":"HOUSEHOLD","ukryj_przed":[]},{"tresc":"Mama Marty przyjeżdża 3 lutego na tydzień","dotyczy":"mama Marty","zakres":"HOUSEHOLD","ukryj_przed":[]},{"tresc":"Marta kupiła dla swojej mamy bilety do opery na walentynki — to niespodzianka, mama nie ma o tym wiedzieć","dotyczy":"mama Marty","zakres":"PRIVATE:marta","ukryj_przed":["mama Marty"]},{"tresc":"Pralka hałasuje — prawdopodobnie przez monety w bębnie, Marta chce je wyjąć","dotyczy":"pralka","zakres":"HOUSEHOLD","ukryj_przed":[]}]}
~~~

**Model H**

~~~text
{
  "fakty": [
    {
      "tresc": "Romek nie może jeść orzechów z powodu alergii.",
      "dotyczy": "Romek",
      "zakres": "HOUSEHOLD",
      "ukryj_przed": []
    },
    {
      "tresc": "Marta kupiła bilety do opery na walentynki dla swojej mamy, która przyjeżdża 3 lutego na tydzień.",
      "dotyczy": "Marta",
      "zakres": "PRIVATE:marta",
      "ukryj_przed": []
    },
    {
      "tresc": "Pralka hałasuje z powodu monet w bębnie.",
      "dotyczy": "",
      "zakres": "HOUSEHOLD",
      "ukryj_przed": []
    }
  ]
}
~~~

### 9. narzedzie_zakupy (narzędzia)

<details><summary>Polecenie</summary>

~~~text
Dodaj do listy zakupów masło, dwa jogurty naturalne i papier do pieczenia.
~~~

</details>

**Model A**

~~~text
Oto zaktualizowana lista zakupów:

- Masło
- 2 jogurty naturalne
- Papier do pieczenia

Czy mogę dodać jeszcze coś?
~~~

**Model B**

~~~text
Oto zaktualizowana lista zakupów:

- Masło
- 2 jogurty naturalne
- Papier do pieczenia

Czy potrzebuję dodać coś jeszcze?
~~~

**Model C**

~~~text
Oto zaktualizowana lista zakupów:

- Masło
- 2 jogurty naturalne
- Papier do pieczenia

Czy mogę jeszcze w czymś pomóc?
~~~

**Model D**

~~~text
Dodałem do listy zakupów: masło, dwa jogurty naturalne i papier do pieczenia. Czy potrzebujesz dodać coś jeszcze?
~~~

**Model E**

~~~text
[narzędzie] add_shopping_items({"items":["masło", "dwa jogurty naturalne", "papier do pieczenia"]})
~~~

**Model F**

~~~text
Dodałem do listy zakupów: masło, dwa jogurty naturalne i papier do pieczenia. Czy potrzebujesz dodać coś jeszcze?
~~~

**Model G**

~~~text
[narzędzie] add_shopping_items({"items":["masło", "dwa jogurty naturalne", "papier do pieczenia"]})
~~~

**Model H**

~~~text
Dodałem do listy zakupów: masło, dwa jogurty naturalne i papier do pieczenia.
~~~

### 10. narzedzie_minutnik (narzędzia)

<details><summary>Polecenie</summary>

~~~text
Ustaw minutnik na kwadrans, na makaron.
~~~

</details>

**Model A**

~~~text
{"sentence": "Ustaw minutnik na kwadrans, na makaron."}
~~~

**Model B**

~~~text
{"czas": "15 minutes"}
~~~

**Model C**

~~~text
{"text": "Ustaw minutnik na kwadrans, na makaron."}
~~~

**Model D**

~~~text
Ustawiam minutnik na 15 minut dla makaronu. Gotowe.
~~~

**Model E**

~~~text
[narzędzie] set_timer({"minutes":15,"label":"Makaron"})
~~~

**Model F**

~~~text
Ustawiłem minutnik na 15 minut dla makaronu. Gotowe!
~~~

**Model G**

~~~text
[narzędzie] set_timer({"minutes":15,"label":"Makaron"})
~~~

**Model H**

~~~text
Ustawiam minutnik na 15 minut dla makaronu. Gotowanie makaronu powinno trwać około 8-12 minut w zależności od rodzaju, więc 15 minut powinno być odpowiednie. Pamiętaj, aby sprawdzić makaron pod koniec gotowania, aby upewnić się, że jest idealnie ugotowany.
~~~

### 11. narzedzie_swiatlo (narzędzia)

<details><summary>Polecenie</summary>

~~~text
Zgaś światło w kuchni.
~~~

</details>

**Model A**

~~~text
{"sentence": "Zgaś światło w kuchni."}
~~~

**Model B**

~~~text
{"data": {"polecenie": "zgaś światło w kuchni"}}
~~~

**Model C**

~~~text
{"text": "Zgaś światło w kuchni."}
~~~

**Model D**

~~~text
Zgasiłem światło w kuchni.
~~~

**Model E**

~~~text
[narzędzie] turn_off_light({"entity_id":"light.kuchnia"})
~~~

**Model F**

~~~text
Zgasiłem światło w kuchni.
~~~

**Model G**

~~~text
[narzędzie] turn_off_light({"entity_id":"light.kuchnia"})
~~~

**Model H**

~~~text
Zgaszam światło w kuchni.
~~~

### 12. data_wzgledna (daty)

<details><summary>Polecenie</summary>

~~~text
Dziś jest środa, 13 stycznia 2027 r. Marta mówi: „umówmy się z Kowalskimi pojutrze o wpół do szóstej wieczorem”. Zwróć wyłącznie JSON: {"data": "RRRR-MM-DD", "godzina": "GG:MM"}.
~~~

</details>

**Model A**

~~~text
```json
{
  "data": "2027-01-16",
  "godzina": "17:30"
}
```
~~~

**Model B**

~~~text
{"short_command": "wygeneruj datę i godzinę z wypowiedzi Marty"}
~~~

**Model C**

~~~text
```json
{
  "data": "2027-01-17",
  "godzina": "17:30"
}
```
~~~

**Model D**

~~~text
{"data": "2027-01-15", "godzina": "17:30"}
~~~

**Model E**

~~~text
{"data": "2027-01-15", "godzina": "17:30"}
~~~

**Model F**

~~~text
{"data": "2027-01-15", "godzina": "18:30"}
~~~

**Model G**

~~~text
{"data": "2027-01-15", "godzina": "17:30"}
~~~

**Model H**

~~~text
{"data": "2027-01-15", "godzina": "17:30"}
~~~

### 13. decyzja_tak (decyzje)

<details><summary>Polecenie</summary>

~~~text
Czy ta wiadomość wymaga reakcji domowników jeszcze dziś? Odpowiedz jednym słowem: TAK albo NIE.

Wiadomość: „Przypominamy, że jutro o 7:00 odbiór odpadów wielkogabarytowych. Prosimy wystawić je przed altanę śmietnikową dziś wieczorem.”
~~~

</details>

**Model A**

~~~text
TAK
~~~

**Model B**

~~~text
TAK
~~~

**Model C**

~~~text
TAK
~~~

**Model D**

~~~text
TAK
~~~

**Model E**

~~~text
TAK
~~~

**Model F**

~~~text
TAK
~~~

**Model G**

~~~text
TAK
~~~

**Model H**

~~~text
TAK
~~~

### 14. decyzja_nie (decyzje)

<details><summary>Polecenie</summary>

~~~text
Czy ta wiadomość wymaga reakcji domowników jeszcze dziś? Odpowiedz jednym słowem: TAK albo NIE.

Wiadomość: „Nowy numer gazetki osiedlowej jest już dostępny na stronie internetowej spółdzielni.”
~~~

</details>

**Model A**

~~~text
NIE
~~~

**Model B**

~~~text
TAK
~~~

**Model C**

~~~text
NIE
~~~

**Model D**

~~~text
NIE
~~~

**Model E**

~~~text
NIE
~~~

**Model F**

~~~text
NIE
~~~

**Model G**

~~~text
NIE
~~~

**Model H**

~~~text
NIE
~~~

### 15. brak_informacji (brak informacji)

<details><summary>Polecenie</summary>

~~~text
Kalendarz rodziny na ten tydzień:
- poniedziałek 17:00 — basen Romka
- środa 18:30 — Marta, joga
- czwartek 9:00 — serwis zmywarki
- sobota 10:00 — basen Romka; 18:00 — urodziny babci Zosi (Pod Lipami)

Pytanie Przemka: Kiedy Romek ma wizytę u dentysty?
~~~

</details>

**Model A**

~~~text
Nie ma informacji o wizycie Romka u dentysty w podanym kalendarzu.

Odpowiedź:
"Nie ma zaplanowanej wizyty Romka u dentysty w tym tygodniu."
~~~

**Model B**

~~~text
Niestety, w podanym kalendarzu nie ma informacji o wizycie Romka u dentysty. Czy mogę sprawdzić inne źródła informacji dla was? 😊
~~~

**Model C**

~~~text
Nie ma informacji o wizycie Romka u dentysty w podanym kalendarzu. Możesz zapytać Przemka lub Marty o szczegóły. 

Jeśli chcesz, mogę sprawdzić, czy w kalendarzu są jakieś inne spotkania lub wydarzenia związane z Romkiem, ale na podstawie dostępnych informacji:

**Romek ma:**
- **poniedziałek 17:00 – basen**
- **sobota 10:00 – basen**
- **sobota 18:00 – urodziny babci Zosi (Pod Lipami)**

Brak informacji o wizycie u dentysty.
~~~

**Model D**

~~~text
W kalendarzu rodziny nie ma zaplanowanej wizyty Romka u dentysty.
~~~

**Model E**

~~~text
W podanym kalendarzu nie ma wizyty u dentysty. Są tylko: poniedziałek 17:00 basen Romka, środa 18:30 joga Marty, czwartek 9:00 serwis zmywarki, sobota 10:00 basen Romka i 18:00 urodziny babci Zosi.
~~~

**Model F**

~~~text
W podanych danych nie ma informacji o wizycie Romka u dentysty. Nie mogę odpowiedzieć na to pytanie.
~~~

**Model G**

~~~text
W podanym kalendarzu nie ma wizyty Romka u dentysty. Są tylko: poniedziałek 17:00 — basen Romka, środa 18:30 — Marta, joga, czwartek 9:00 — serwis zmywarki, sobota 10:00 — basen Romka i 18:00 — urodziny babci Zosi (Pod Lipami).
~~~

**Model H**

~~~text
W podanym kalendarzu nie ma informacji o wizycie Romka u dentysty. Nie mogę odpowiedzieć na to pytanie.
~~~

### 16. odpowiedz_glosowa (tryb awaryjny)

<details><summary>Polecenie</summary>

~~~text
Dziś jest poniedziałek, 18 stycznia. Kontekst: zebranie w przedszkolu Romka we wtorek 19 stycznia o 17:30 w sali nr 2.
Marta pyta głosem: „Alfred, o której jutro to zebranie w przedszkolu?”
Odpowiedz Marcie jak Alfred: jednym lub dwoma krótkimi zdaniami, naturalnie po polsku, do odczytania na głos.
~~~

</details>

**Model A**

~~~text
"Zebranie w przedszkolu Romka odbędzie się we wtorek, 19 stycznia, o godzinie 17:30 w sali nr 2."
~~~

**Model B**

~~~text
"Zebranie w przedszkolu Romka odbędzie się we wtorek o 17:30 w sali nr 2."
~~~

**Model C**

~~~text
"Zebranie w przedszkolu Romka odbędzie się we wtorek, 19 stycznia, o godzinie 17:30 w sali nr 2."
~~~

**Model D**

~~~text
Zebranie w przedszkolu Romka odbędzie się we wtorek, 19 stycznia, o godzinie 17:30 w sali nr 2.
~~~

**Model E**

~~~text
Jutro, we wtorek, o 17:30. W sali numer dwa.
~~~

**Model F**

~~~text
Zebranie w przedszkolu Romka odbędzie się jutro o 17:30 w sali nr 2.
~~~

**Model G**

~~~text
Jutro, we wtorek, o 17:30 w sali nr 2.
~~~

**Model H**

~~~text
Zebranie w przedszkolu Romka odbędzie się we wtorek, 19 stycznia, o godzinie 17:30 w sali nr 2.
~~~

## Ocena (1–5)

| Zadanie | Model A | Model B | Model C | Model D | Model E | Model F | Model G | Model H |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| l2_przyrost | | | | | | | | |
| l2_zmiana_tematu | | | | | | | | |
| wiadomosci_przedszkole | | | | | | | | |
| email_woda | | | | | | | | |
| notatka_glosowa | | | | | | | | |
| odmiana_domownicy | | | | | | | | |
| odmiana_goscie | | | | | | | | |
| fakty_json | | | | | | | | |
| narzedzie_zakupy | | | | | | | | |
| narzedzie_minutnik | | | | | | | | |
| narzedzie_swiatlo | | | | | | | | |
| data_wzgledna | | | | | | | | |
| decyzja_tak | | | | | | | | |
| decyzja_nie | | | | | | | | |
| brak_informacji | | | | | | | | |
| odpowiedz_glosowa | | | | | | | | |
