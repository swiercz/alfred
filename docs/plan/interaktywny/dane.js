/* Dane interaktywnego planu mieszkania (index.html).
 *
 * Współrzędne: piksele rzutu PDF, tak jak w docs/plan/generuj_plany.py (oś y w dół, 1 px ≈ 1,72 cm).
 * Kąty zasięgów i pole „kierunek” (kamery, czujki PIR, kinkiety): stopnie, 0° = w prawo, 90° = w górę rysunku
 * (przeciwnie do ruchu wskazówek zegara).
 * Statusy urządzeń: istnieje | planowane | propozycja. Pole „orientacyjnie” = położenie do potwierdzenia.
 * Przy zmianie położenia urządzeń zaktualizuj też generuj_plany.py (obrazy PNG w docs/img).
 * Wymiary, punkty świetlne, pętle podłogówki, obszary HPS w salonie i rozkład łazienki są w warstwy.js (generowane z docs/plan/warstwy.json)
 * — elementy z nich buduje kod na końcu tego pliku.
 */
(function () {
  'use strict';

  var DESIGN = '../../../DESIGN.md';
  var DOMOFON = '../../../DESIGN-domofon.md';
  var HPS = '../../../DESIGN-hps.md';
  var MMWAVE = '../../czujniki-mmwave.md';
  var MIKROFONY = '../../mikrofony.md';
  var ANALIZA = '../../plan-mieszkania-analiza.md';

  function L(tekst, href) { return { tekst: tekst, href: href }; }

  var K = {
    sciana: '#3a3a3a', podloga: '#f3e8d6', podlogaLazienka: '#e3ecf1', podlogaSchowek: '#e7e7e7',
    podlogaBalkon: '#eeeeee', tekst: '#2f2f2f', szklo: '#45a9d8', drewno: '#d8b98e', drewnoKrawedz: '#8a6a45',
    szafa: '#eadbbf', szafaLinia: '#b99c70'
  };
  var W = K.drewno, WE = K.drewnoKrawedz;

  var NODE = '#1f6feb', MMW = '#1d6f65', MMW_ZASIEG = '#2a9d8f', PRYW = '#6c3483';

  function krzesla(lista, s) {
    return lista.map(function (p) { return { p: 'krzeslo', cx: p[0], cy: p[1], s: s || 8 }; });
  }

  window.PLAN_DANE = {
    meta: {
      tytul: 'Plan mieszkania — Alfred',
      skala: 0.0172,
      poczatek: [112, 643],
      zrodlo: 'Przerysowane z planu PDF z oznaczeniami (docs/plan/zrodla); wymiary w cm — warstwa „Wymiary”.',
      aktualizacja: '2026-12-18 (DESIGN.md v2.30)'
    },
    kolory: K,
    widok: [45, 150, 1005, 600],

    sciany: [[67, 212], [500, 212], [500, 232], [675, 232], [675, 187], [950, 187], [1030, 688], [70, 688]],

    pomieszczenia: [
      { id: 'dziecko', nazwa: 'Pokój Romka', pow: '14,4 m²', etykieta: [250, 372],
        poly: [[112, 247], [362, 247], [362, 358], [392, 358], [392, 430], [112, 430]],
        opis: 'Osobne drzwi z korytarza (prawe, otwierane na stronę salonu; zamknięte, gdy Romek śpi); okno w lewej ścianie. Ściana z sypialnią i biurem: cegła dziurawka na sztorc. Łóżko 140×70, szafa 150×65, biureczko 310×45 pod oknem. Podłogówka frezowana (pętla F, ok. 2 cm pod posadzką). Mikrofon kamery Tapo: polecenia i ciągła transkrypcja; z kamery także pojedyncze klatki do identyfikacji osób.' },
      { id: 'sypialnia', nazwa: 'Sypialnia', etykieta: [190, 508],
        poly: [[112, 437], [270, 437], [270, 643], [112, 643]],
        opis: 'Część sypialniana pomieszczenia 20 m² (270 cm od ściany z oknem do szklanej ścianki), dostępna wyłącznie przez biuro. Łóżko 180×200 z półeczkami w zagłówku, komoda 85×50. Brak czujki PIR — szkło blokuje podczerwień. Podłogówka frezowana (pętla G, ok. 2 cm pod posadzką).' },
      { id: 'biuro', nazwa: 'Biuro', podpis: 'sypialnia + biuro: 20 m²', etykieta: [352, 530],
        poly: [[270, 437], [365, 437], [447, 515], [447, 643], [270, 643]],
        opis: 'Część biurowa pomieszczenia 20 m², bez okna. Drzwi w skośnej ścianie od korytarza (prawe, otwierane na stronę salonu); do sypialni szklana ścianka loftowa z podwójnymi drzwiami przesuwnymi. Biurko 245×70 na dwa stanowiska, regały 120×30 i 70×50, szafa 150×60. Podłogówka frezowana (pętla H, ok. 2 cm pod posadzką).' },
      { id: 'lazienka', nazwa: 'Łazienka', pow: '6,9 m²', etykieta: [790, 262], podloga: 'url(#wzor-plytki)',
        poly: [[712, 222], [915, 222], [925, 298], [812, 298], [812, 344], [712, 344]],
        opis: 'Drzwi z przedpokoju (prawe, otwierane na stronę salonu); na rzucie bez okna. Ściana z salonem: płyty g-k. Stelaż podtynkowy z WC i dwie szafki przy górnej ścianie, umywalka przy ścianie od strony przedpokoju, prysznic walk-in ze szklaną ścianką w prawej części, grzejnik CO z grzałką elektryczną (gniazdko Aqara). Podłogówka tradycyjna (pętla A). Bez mikrofonów i kamer; czujnik obecności podaje tylko „zajęta / wolna”.' },
      { id: 'schowek', nazwa: 'Schowek', pow: '3,1 m²', etykieta: [437, 262], podloga: K.podlogaSchowek,
        poly: [[398, 245], [472, 245], [472, 280], [500, 280], [500, 320], [518, 320], [518, 352], [398, 352]],
        opis: 'Szafa sterownicza i teletechniczna; pralka w lewym rogu tuż za drzwiami. Drzwi z korytarza (prawe, otwierane na stronę salonu).' },
      { id: 'salon', nazwa: 'Salon z aneksem', pow: '46,5 m²', etykieta: [690, 425],
        poly: [[575, 262], [650, 262], [700, 265], [700, 350], [818, 350], [818, 318], [925, 318], [965, 563],
          [812, 563], [812, 645], [480, 645], [480, 505], [462, 490], [405, 432], [398, 420], [398, 358],
          [532, 358], [532, 265], [575, 265]],
        opis: 'Open space z aneksem kuchennym i przedpokojem. Wejście w górnej ścianie (drzwi otwierane na zewnątrz, na korytarz kamienicy), dwa okna w dolnej, drzwi balkonowe obok jadalni. Szafa 135×66 przy wejściu, szafka RTV, narożnik 240 + 170, stół 200×105 z 6 krzesłami, zabudowa kuchenna wzdłuż prawej ściany. Podłogówka tradycyjna (pętle B–E).' },
      { id: 'balkon', nazwa: 'Balkon', pow: '2,9 m²', etykieta: [918, 640], podloga: 'url(#wzor-deski)',
        poly: [[848, 600], [985, 600], [998, 685], [848, 685]],
        opis: 'Wejście przez drzwi balkonowe z salonu.' }
    ],

    okna: [
      { x1: 67, y1: 275, x2: 112, y2: 380, o: 'v' },
      { x1: 67, y1: 490, x2: 112, y2: 595, o: 'v' },
      { x1: 580, y1: 645, x2: 705, y2: 688, o: 'h' },
      { x1: 748, y1: 645, x2: 793, y2: 688, o: 'h' },
      { x1: 862, y1: 563, x2: 938, y2: 600, o: 'h' }
    ],
    otwory: [
      [575, 232, 650, 266], [391, 362, 399, 418], [699, 287, 713, 343], [432, 351, 485, 359],
      { poly: [[416.4, 443.6], [459.2, 487.1], [439.4, 507.8], [395.3, 465.8]] }
    ],
    // Drzwi wewnętrzne prawe, otwierane na stronę salonu; wejściowe otwierane na zewnątrz (na korytarz kamienicy).
    // z = zawias, do = koniec skrzydła w pozycji zamkniętej, ccw = otwieranie przeciwnie do ruchu wskazówek zegara.
    drzwi: [
      { z: [650, 232], do: [590, 232], kat: 90, ccw: false },          // wejściowe
      { z: [398, 362], do: [398, 418], kat: 90, ccw: true },           // pokój Romka
      { z: [700, 343], do: [700, 287], kat: 90, ccw: true },           // łazienka
      { z: [485, 358], do: [432, 358], kat: 90, ccw: true },           // schowek
      { z: [416.4, 443.6], do: [459.2, 487.1], kat: 90, ccw: true }    // biuro
    ],
    szklo: {
      linie: [[[270, 437], [270, 470]], [[270, 612], [270, 643]]],
      skrzydla: [[265.5, 468, 270.5, 546], [269.5, 535, 274.5, 614]]
    },

    meble: [].concat(
      [
        // Pokój Romka
        { p: 'rect', x1: 200, y1: 247, x2: 290, y2: 290, fill: '#fff', stroke: '#8a8a8a', sw: 0.9 },
        { p: 'rect', x1: 226, y1: 250, x2: 287, y2: 287, fill: '#dfe9f3', stroke: '#a9bccd', sw: 0.6 },
        { p: 'rect', x1: 204, y1: 252, x2: 222, y2: 285, rx: 2.3, fill: '#fff', stroke: '#9a9a9a', sw: 0.6 },
        { p: 'text', x: 256, y: 268, t: 'łóżko' },
        { p: 'szafa', x1: 318, y1: 247, x2: 362, y2: 338 },
        { p: 'rect', x1: 112, y1: 247, x2: 148, y2: 428, fill: W, stroke: WE, sw: 0.9 },
        { p: 'text', x: 130, y: 300, t: 'biureczko', rot: -90 },
        { p: 'krzeslo', cx: 162, cy: 340, s: 8 },
        // Sypialnia
        { p: 'rect', x1: 130, y1: 527, x2: 235, y2: 643, fill: '#fff', stroke: '#8a8a8a', sw: 0.9 },
        { p: 'rect', x1: 133, y1: 530, x2: 232, y2: 606, fill: '#dfe9f3', stroke: '#a9bccd', sw: 0.6 },
        { p: 'rect', x1: 137, y1: 611, x2: 180, y2: 631, rx: 2.9, fill: '#fff', stroke: '#9a9a9a', sw: 0.6 },
        { p: 'rect', x1: 186, y1: 611, x2: 229, y2: 631, rx: 2.9, fill: '#fff', stroke: '#9a9a9a', sw: 0.6 },
        { p: 'rect', x1: 130, y1: 633, x2: 235, y2: 643, fill: W, stroke: WE, sw: 0.8 },
        { p: 'line', x1: 165, y1: 633, x2: 165, y2: 643, stroke: WE, sw: 0.5 },
        { p: 'line', x1: 200, y1: 633, x2: 200, y2: 643, stroke: WE, sw: 0.5 },
        { p: 'text', x: 182, y: 570, t: 'łóżko 180×200' },
        { p: 'rect', x1: 155, y1: 437, x2: 204, y2: 466, fill: W, stroke: WE, sw: 0.9 },
        { p: 'text', x: 180, y: 458, t: 'komoda', size: 6.6 },
        // Biuro
        { p: 'szafa', x1: 278, y1: 437, x2: 365, y2: 472 },
        { p: 'rect', x1: 272, y1: 602, x2: 412, y2: 643, fill: W, stroke: WE, sw: 0.9 },
        { p: 'text', x: 342, y: 631, t: 'biurko (2 stanowiska)', size: 6.9 }
      ],
      krzesla([[302, 589], [374, 589]], 9),
      [
        { p: 'rect', x1: 421, y1: 520, x2: 447, y2: 604, fill: W, stroke: WE, sw: 0.9 },
        { p: 'line', x1: 421, y1: 534, x2: 447, y2: 534, stroke: WE, sw: 0.5 },
        { p: 'line', x1: 421, y1: 548, x2: 447, y2: 548, stroke: WE, sw: 0.5 },
        { p: 'line', x1: 421, y1: 562, x2: 447, y2: 562, stroke: WE, sw: 0.5 },
        { p: 'line', x1: 421, y1: 576, x2: 447, y2: 576, stroke: WE, sw: 0.5 },
        { p: 'line', x1: 421, y1: 590, x2: 447, y2: 590, stroke: WE, sw: 0.5 },
        { p: 'text', x: 434, y: 562, t: 'regał', size: 6.6, rot: -90 },
        { p: 'rect', x1: 412, y1: 606, x2: 447, y2: 643, fill: W, stroke: WE, sw: 0.9 },
        // Salon: RTV, narożnik, stolik, stół, szafa przy wejściu
        { p: 'rect', x1: 480, y1: 505, x2: 500, y2: 640, fill: '#a47e56', stroke: WE, sw: 0.9 },
        { p: 'rect', x1: 488, y1: 545, x2: 494, y2: 610, fill: '#1f1f1f' },
        { p: 'text', x: 507, y: 578, t: 'TV', size: 6.6, rot: -90 },
        { p: 'poly', pts: [[545, 497], [662, 497], [662, 622], [600, 622], [600, 540], [545, 540]], fill: '#c7d0d6', stroke: '#76848d', sw: 0.9 },
        { p: 'poly', pts: [[545, 497], [662, 497], [662, 622], [652, 622], [652, 507], [545, 507]], fill: '#98a7b1' },
        { p: 'rect', x1: 545, y1: 507, x2: 553, y2: 540, fill: '#98a7b1' },
        { p: 'rect', x1: 600, y1: 614, x2: 652, y2: 622, fill: '#98a7b1' },
        { p: 'line', x1: 590, y1: 507, x2: 590, y2: 540, stroke: '#76848d', sw: 0.6 },
        { p: 'line', x1: 622, y1: 507, x2: 622, y2: 540, stroke: '#76848d', sw: 0.6 },
        { p: 'line', x1: 600, y1: 576, x2: 652, y2: 576, stroke: '#76848d', sw: 0.6 },
        { p: 'text', x: 600, y: 524, t: 'narożnik' },
        { p: 'circle', cx: 560, cy: 585, r: 13, fill: W, stroke: WE, sw: 0.9 },
        { p: 'text', x: 560, y: 606, t: 'stolik', size: 6 },
        { p: 'rect', x1: 735, y1: 498, x2: 807, y2: 622, fill: W, stroke: WE, sw: 0.9 },
        { p: 'text', x: 771, y: 560, t: 'stół' }
      ],
      krzesla([[722, 518], [722, 556], [722, 594], [771, 487], [818, 518], [818, 548]]),
      [
        { p: 'szafa', x1: 532, y1: 265, x2: 570, y2: 355 },
        // Aneks kuchenny
        { p: 'poly', pts: [[852, 322], [925, 318], [965, 563], [935, 560], [918, 548], [893, 352], [852, 352]], fill: '#d6d6d6', stroke: '#7f7f7f', sw: 0.9 },
        { p: 'rect', x1: 818, y1: 318, x2: 852, y2: 352, fill: '#fbfbfb', stroke: '#7f7f7f', sw: 0.9 },
        { p: 'text', x: 835, y: 335, t: 'lodówka', size: 6 },
        { p: 'grupa', cx: 916.5, cy: 383.5, rot: -7.3, items: [
          { p: 'rect', x1: 903, y1: 372, x2: 930, y2: 395, rx: 2.3, fill: '#c9d6df', stroke: '#6f8796', sw: 0.8 },
          { p: 'rect', x1: 907.3, y1: 376.1, x2: 925.7, y2: 390.9, rx: 1.7, fill: '#a8c3d6', stroke: '#6f8796', sw: 0.6 }
        ] },
        { p: 'grupa', cx: 931, cy: 489.5, rot: -7.3, items: [
          { p: 'rect', x1: 916, y1: 476, x2: 946, y2: 503, fill: '#272727', stroke: '#b59400', sw: 0.9 },
          { p: 'circle', cx: 924, cy: 483.7, r: 4.4, stroke: '#8a8a8a', sw: 0.7 },
          { p: 'circle', cx: 938, cy: 483.7, r: 3.5, stroke: '#8a8a8a', sw: 0.7 },
          { p: 'circle', cx: 924, cy: 495.3, r: 3.5, stroke: '#8a8a8a', sw: 0.7 },
          { p: 'circle', cx: 938, cy: 495.3, r: 4.4, stroke: '#8a8a8a', sw: 0.7 }
        ] },
        { p: 'text', x: 888, y: 386, t: 'zlew', size: 6.6, color: '#3f6d8c' },
        { p: 'text', x: 896, y: 490, t: 'płyta', size: 6.6, color: '#7a6400' },
        { p: 'text', x: 935, y: 440, t: 'zabudowa kuchenna', size: 6.6, rot: 82 },
        // Schowek: pralka w lewym rogu tuż za drzwiami
        { p: 'rect', x1: 399, y1: 317, x2: 431, y2: 351, fill: '#fff', stroke: '#8a8a8a', sw: 0.8 },
        { p: 'circle', cx: 415, cy: 334, r: 10, fill: '#dfe9f3', stroke: '#8a8a8a', sw: 0.6 },
        { p: 'text', x: 415, y: 311, t: 'pralka', size: 6 }
      ]
    ),

    opisy: [
      { p: 'text', x: 614, y: 345, t: 'przedpokój', size: 8.3, italic: true, color: '#6d6d6d' },
      { p: 'text', x: 452, y: 398, t: 'korytarz', size: 8.3, italic: true, color: '#6d6d6d' },
      { p: 'text', x: 862, y: 452, t: 'aneks\nkuchenny', size: 8.3, italic: true, color: '#6d6d6d' },
      { p: 'text', x: 621, y: 213, t: 'WEJŚCIE', size: 8.3, bold: true, color: '#5d4037' },
      { p: 'podzialka', x: 112, y: 718 }
    ],

    warstwy: [
      { id: 'meble', nazwa: 'Meble', kolor: '#c9a36b', opis: 'Umeblowanie według planu z oznaczeniami (str. 2).' },
      { id: 'opisy', nazwa: 'Opisy', kolor: '#6b6b6b', opis: 'Nazwy i powierzchnie pomieszczeń, opisy stref, podziałka.' },
      { id: 'wymiary', nazwa: 'Wymiary (cm)', kolor: '#1f4fd8',
        opis: 'Wszystkie wymiary z planu PDF (str. 1): niebieskie — ściany, zielone — otwory okienne i drzwiowe; czerwony — 270 cm dopisane przez Przemka (położenie szklanej ścianki). Liczby są z planu, nie z rysunku.',
        legenda: [
          { wzor: 'wymiar', kolor: '#1f4fd8', tekst: 'wymiar ściany (cm)' },
          { wzor: 'wymiar', kolor: '#1c8a3a', tekst: 'wymiar otworu — okno, drzwi (cm)' },
          { wzor: 'wymiar', kolor: '#b00020', tekst: '270 cm — od ściany z oknem do szklanej ścianki' }
        ] },
      { id: 'bezpieczenstwo', nazwa: 'Kamery, alarm i wejście', kolor: '#d62828',
        opis: 'Kamera Reolink, czujki PIR alarmu, kontaktrony, zamek Nuki, domofon i dzwonek. Kamera Dahua jest poza mieszkaniem.',
        legenda: [
          { symbol: 'kamera', kolor: '#d62828', obrys: '#5c0a0a', rozmiar: 15, tekst: 'kamera Reolink 180°' },
          { wzor: 'zasieg', kolor: '#ff5a5f', tekst: 'pole widzenia Reolinka (orientacyjnie)' },
          { symbol: 'pir', kolor: '#f08c2e', obrys: '#7a3d00', rozmiar: 13, tekst: 'czujka ruchu PIR alarmu (pod sufitem)' },
          { wzor: 'zasieg', kolor: '#f4a261', tekst: 'zasięg PIR: ok. 110–120° (szkło blokuje podczerwień)' },
          { symbol: 'kwadrat', kolor: '#7b2cbf', obrys: '#fff', tekst: 'kontaktron' },
          { symbol: 'kwadrat', kolor: '#37474f', obrys: '#fff', tekst: 'zamek Nuki' },
          { symbol: 'kamera', kolor: '#c3ccd4', obrys: '#56636f', rozmiar: 15, tekst: 'kamera Tapo (klatki i dźwięk dla Alfreda)' },
          { symbol: 'kamera', kolor: '#eeeeee', obrys: '#7f1d1d', rozmiar: 15, tekst: 'kamera Dahua (poza mieszkaniem)' },
          { symbol: 'kwadrat', kolor: '#6d4c41', obrys: '#fff', tekst: 'unifon domofonu ACO' },
          { symbol: 'kolo', kolor: '#6d4c41', obrys: '#fff', tekst: 'przycisk dzwonka (w HA)' }
        ] },
      { id: 'czujniki', nazwa: 'Temperatura, zalanie, dym', kolor: '#c0392b',
        opis: 'Czujniki Aqara w Home Assistant. Czujników czadu i gazu nie ma (kocioł stoi w piwnicy).',
        legenda: [
          { symbol: 'litera', litera: 'T', kolor: '#fff', obrys: '#c0392b', tekst: 'temperatura i wilgotność (Aqara)' },
          { symbol: 'trojkat', kolor: '#1e88e5', tekst: 'czujnik zalania' },
          { symbol: 'pieciokat', kolor: '#e0e0e0', obrys: '#424242', tekst: 'czujnik dymu (Aqara)' }
        ] },
      { id: 'interfejsy', nazwa: 'Ekrany, głośniki i komputery', kolor: '#2e7d32',
        opis: 'Tablet przy wejściu (kanał Alfreda), głośniki Echo, Dell Wyse oraz urządzenia poza projektem Alfreda: wyświetlacze e-ink (pogoda i kalendarz) i matryca Ulanzi (status Alfreda z MQTT, DESIGN.md pkt 3.3.K).',
        legenda: [
          { symbol: 'kwadrat', kolor: '#2e7d32', tekst: 'tablet przy wejściu' },
          { symbol: 'kwadrat', kolor: '#4a4a4a', obrys: '#fff', tekst: 'wyświetlacz e-ink (pogoda i kalendarz, poza Alfredem)' },
          { symbol: 'kwadrat', kolor: '#ffb703', tekst: 'Ulanzi TC001 (status Alfreda z MQTT)' },
          { symbol: 'kwadrat', kolor: '#34495e', obrys: '#fff', tekst: 'Dell Wyse J4105' },
          { symbol: 'kolo', kolor: '#3cc1e6', tekst: 'Amazon Echo (co najwyżej głośnik)' }
        ] },
      { id: 'multimedia', nazwa: 'Kino domowe', kolor: '#6a4c93',
        opis: 'Szafka RTV z amplitunerem Denon, projektor na windzie sufitowej i ekran.',
        legenda: [
          { symbol: 'kwadrat', kolor: '#6a4c93', obrys: '#fff', tekst: 'szafka RTV (kino domowe)' },
          { symbol: 'romb', kolor: '#6a4c93', tekst: 'projektor na windzie sufitowej' },
          { wzor: 'linia', kolor: '#6a4c93', dash: '6 3', grubosc: 3, tekst: 'ekran projekcyjny' }
        ] },
      { id: 'oswietlenie', nazwa: 'Oświetlenie', kolor: '#e0a100',
        opis: 'Sufit podwieszany z płyt g-k w całym mieszkaniu: oczka fi60, lampy wiszące i kinkiety Philips Hue. Położenie punktów orientacyjne (ze szkicu Przemka). Sterowanie: Kincony T16M ze sterownikiem PLC (schowek), kinkiety przez Hue.',
        legenda: [
          { symbol: 'oczko', rozmiar: 8, tekst: 'oczko fi60 wpuszczane w sufit' },
          { symbol: 'lampa', rozmiar: 11, tekst: 'lampa wisząca' },
          { symbol: 'kinkiet', kolor: '#ffd60a', obrys: '#9a7d00', rozmiar: 11, tekst: 'kinkiet Philips Hue RGB' }
        ] },
      { id: 'ogrzewanie', nazwa: 'Ogrzewanie i klimatyzacja', kolor: '#e4572e',
        opis: 'Osiem pętli podłogówki: A–E tradycyjne (rury w jastrychu, ok. 7 cm pod posadzką), F–H frezowane (wylewka samopoziomująca, ok. 2 cm pod posadzką). Grzejnik w łazience z grzałką na gniazdku Aqara, klimatyzator AUX. Kocioł Viessmann i rozdzielacz są w kotłowni w piwnicy. Kocioł pracuje w trybie pogodowym; ogrzewanie, CWU i grzałka działają niezależnie od Alfreda, który tylko włącza i wyłącza tryb HOLIDAY w Home Assistant.',
        legenda: [
          { wzor: 'obszar', kolor: '#e4572e', dash: '6 3', tekst: 'pętla tradycyjna (~7 cm pod posadzką)' },
          { wzor: 'obszar', kolor: '#7b2cbf', dash: '2 2', tekst: 'pętla frezowana (~2 cm pod posadzką)' },
          { wzor: 'prostokat', kolor: '#f7c6dc', obrys: '#d63384', tekst: 'grzejnik łazienkowy (CO + grzałka)' },
          { symbol: 'kwadrat', kolor: '#fff', obrys: '#d63384', tekst: 'gniazdko Aqara (grzałka grzejnika)' },
          { wzor: 'prostokat', kolor: '#eef4f9', obrys: '#5b7c99', dash: '3 2', tekst: 'klimatyzator AUX (pod sufitem)' }
        ] },
      { id: 'instalacje', nazwa: 'Instalacje i sieć', kolor: '#546e7a',
        opis: 'Szafa sterownicza w schowku, Brix, pralka i zmywarka, klimatyzator i gniazdko grzałki. Piwnica (poza planem): kocioł Viessmann, CWU, rozdzielacz podłogówki, Kincony KC868-A16v3, gazomierz (w HA), wodomierz (jeszcze nie w HA).',
        legenda: [
          { symbol: 'rack', kolor: '#546e7a', tekst: 'szafa sterownicza i teletechniczna' },
          { symbol: 'kwadrat', kolor: '#78909c', obrys: '#fff', tekst: 'komputer (Brix)' },
          { wzor: 'prostokat', kolor: '#fafafa', obrys: '#78909c', tekst: 'pralka, zmywarka' }
        ] },
      { id: 'mmwave', nazwa: 'Czujniki mmWave (propozycja)', kolor: MMW_ZASIEG,
        opis: 'Siedem czujników M1–M7 pokrywających całe mieszkanie; propozycja modeli w docs/czujniki-mmwave.md.',
        legenda: [
          { symbol: 'kolo', kolor: MMW, obrys: '#fff', status: 'propozycja', tekst: 'czujnik mmWave' },
          { wzor: 'zasieg', kolor: MMW_ZASIEG, tekst: 'zasięg w swoim pomieszczeniu' },
          { wzor: 'kreski', kolor: MMW_ZASIEG, tekst: 'wiązka w sąsiednim pomieszczeniu (do zamaskowania)' },
          { wzor: 'linia', kolor: '#d62828', dash: '4 3', tekst: 'strefa wykluczona (żaluzje klimatyzatora)' }
        ] },
      { id: 'audio', nazwa: 'Audio Alfreda (propozycja)', kolor: NODE,
        opis: 'Węzły A1–A6 z ciągłym nasłuchem w salonie, biurze i sypialni oraz mikrofony kamer: A7 (Reolink, pomocniczo) i A8 (Tapo, pokój Romka); uzasadnienie w docs/mikrofony.md.',
        legenda: [
          { symbol: 'kolo', kolor: NODE, obrys: '#fff', tekst: 'mikrofon konferencyjny Jabra Speak2 40' },
          { symbol: 'szesciokat', kolor: NODE, obrys: '#fff', tekst: 'ReSpeaker XVF3800 z sygnałem z Denona' },
          { symbol: 'romb', kolor: NODE, obrys: '#fff', tekst: 'satelita Home Assistant Voice' },
          { symbol: 'kwadrat', kolor: NODE, obrys: '#fff', tekst: 'tablet przy wejściu (A1)' },
          { symbol: 'kamera', kolor: NODE, obrys: '#0b3a8f', rozmiar: 15, tekst: 'mikrofon kamery (A7, A8)' },
          { wzor: 'zasieg', kolor: NODE, tekst: 'zasięg węzła (orientacyjnie)' },
          { wzor: 'krata', kolor: '#8a8a8a', tekst: 'bez mikrofonów (łazienka)' },
          { wzor: 'linia', kolor: '#555555', dash: '3 3', tekst: 'odległość od środka stołu' }
        ] },
      { id: 'prywatnosc', nazwa: 'Prywatność i strefy', kolor: '#8e44ad',
        opis: 'Łazienka bez mikrofonów, cisza podczas wideorozmowy przy biurku i uwagi o prywatności.',
        legenda: [
          { wzor: 'krata', kolor: '#8a8a8a', tekst: 'bez mikrofonów (łazienka)' },
          { wzor: 'kreski', kolor: '#8e44ad', tekst: 'cisza podczas wideorozmowy przy biurku' },
          { wzor: 'tekst', kolor: PRYW, tekst: 'uwagi o prywatności' }
        ] },
      { id: 'hps', nazwa: 'Obszary HPS (Home Assistant)', kolor: '#3949ab',
        opis: 'Podział otwartej przestrzeni salonu na obszary, które HPS podaje w Home Assistant jako pomieszczenie domownika: wejście, salon, RTV i kuchnia (aneks ze stołem). Pozostałe pomieszczenia są osobnymi wartościami. Granice orientacyjne, z histerezą ok. 0,3–0,5 m.',
        legenda: [
          { wzor: 'obszar-gladki', kolor: '#00897b', tekst: 'wejście — przy drzwiach' },
          { wzor: 'obszar-gladki', kolor: '#3949ab', tekst: 'salon — reszta pomieszczenia' },
          { wzor: 'obszar-gladki', kolor: '#8e24aa', tekst: 'RTV — telewizor i narożnik' },
          { wzor: 'obszar-gladki', kolor: '#ef6c00', tekst: 'kuchnia — aneks i stół' }
        ] }
    ],

    widoki: [
      { id: 'stan', nazwa: 'Stan obecny', warstwy: ['meble', 'opisy', 'bezpieczenstwo', 'czujniki', 'interfejsy', 'multimedia', 'instalacje'], krycieMebli: 0.55 },
      { id: 'umeblowanie', nazwa: 'Umeblowanie', warstwy: ['meble', 'opisy'], krycieMebli: 1 },
      { id: 'wymiary', nazwa: 'Wymiary', warstwy: ['meble', 'opisy', 'wymiary'], krycieMebli: 0.25 },
      { id: 'oswietlenie', nazwa: 'Oświetlenie', warstwy: ['meble', 'opisy', 'oswietlenie'], krycieMebli: 0.45 },
      { id: 'ogrzewanie', nazwa: 'Ogrzewanie', warstwy: ['meble', 'opisy', 'ogrzewanie', 'czujniki'], krycieMebli: 0.3 },
      { id: 'mmwave', nazwa: 'mmWave', warstwy: ['meble', 'opisy', 'mmwave'], krycieMebli: 0.5 },
      { id: 'audio', nazwa: 'Audio', warstwy: ['meble', 'opisy', 'audio'], krycieMebli: 0.5 },
      { id: 'prywatnosc', nazwa: 'Prywatność', warstwy: ['meble', 'opisy', 'prywatnosc', 'bezpieczenstwo', 'interfejsy'], krycieMebli: 0.5 },
      { id: 'hps', nazwa: 'Obszary HPS', warstwy: ['meble', 'opisy', 'hps'], krycieMebli: 0.45 },
      { id: 'wszystko', nazwa: 'Wszystko', warstwy: '*', krycieMebli: 0.4 }
    ],
    domyslnyWidok: 'stan',

    elementy: [
      // ---------------- Kamery, alarm i wejście ----------------
      { typ: 'urzadzenie', id: 'reolink', warstwy: ['bezpieczenstwo'], status: 'istnieje',
        nazwa: 'Kamera Reolink 180°', model: 'Reolink Duo 2V', xy: [808, 567],
        symbol: 'kamera', kierunek: 118, kolor: '#d62828', obrys: '#5c0a0a', rozmiar: 18,
        etykieta: { tekst: 'Reolink 180° (280 cm)', dx: 67, dy: -29, kolor: '#9d0208' },
        zasieg: { ksztalt: 'wycinek', r_m: 9, od: 28, do: 208, przyciecie: 'salon', kolor: '#ff5a5f', krycie: 0.12 },
        opis: 'Pod sufitem (280 cm), w narożniku przy stole jadalnym i drzwiach balkonowych. Patrzy po przekątnej salonu na szafę przy wejściu. Mapowanie osób na plan (x, y), śledzenie trajektorii i rozpoznawanie pozy (YOLO-Pose). Płytę indukcyjną widać. Nagrania z dźwiękiem w QVR Pro na QNAP-ie; mikrofon kamery jest też pomocniczym źródłem dźwięku dla Alfreda (A7).',
        uwagi: 'Poza kadrem lub na jego krawędzi: wnętrza pokoi, łazienki i schowka, drzwi balkonowe i balkon oraz prawa strona stołu tuż przy kamerze.',
        linki: [L('DESIGN.md — pkt 2.2', DESIGN), L('Analiza planu mieszkania', ANALIZA)] },
      { typ: 'urzadzenie', id: 'pir-salon', warstwy: ['bezpieczenstwo'], status: 'istnieje',
        nazwa: 'Czujka ruchu PIR — salon', model: 'system alarmowy (PLC)', xy: [796, 552],
        symbol: 'pir', kierunek: 125, kolor: '#f08c2e', obrys: '#7a3d00', rozmiar: 13,
        etykieta: { tekst: 'PIR', dx: -32, dy: -20, kolor: '#b05a12' },
        zasieg: { ksztalt: 'wycinek', r_m: 9, od: 67.5, do: 182.5, przyciecie: 'salon', kolor: '#f4a261', krycie: 0.13 },
        opis: 'Pod sufitem, obok kamery Reolink.' },
      { typ: 'urzadzenie', id: 'pir-dziecko', warstwy: ['bezpieczenstwo'], status: 'istnieje',
        nazwa: 'Czujka ruchu PIR — pokój Romka', model: 'system alarmowy (PLC)', xy: [370, 424],
        symbol: 'pir', kierunek: 140, kolor: '#f08c2e', obrys: '#7a3d00', rozmiar: 13,
        etykieta: { tekst: 'PIR', dx: 32, dy: -14, kolor: '#b05a12' },
        zasieg: { ksztalt: 'wycinek', r_m: 6, od: 82.5, do: 197.5, przyciecie: 'dziecko', kolor: '#f4a261', krycie: 0.13 },
        opis: 'Pod sufitem, przy drzwiach.' },
      { typ: 'urzadzenie', id: 'pir-biuro', warstwy: ['bezpieczenstwo'], status: 'istnieje',
        nazwa: 'Czujka ruchu PIR — biuro', model: 'system alarmowy (PLC)', xy: [381, 458],
        symbol: 'pir', kierunek: 253, kolor: '#f08c2e', obrys: '#7a3d00', rozmiar: 13,
        etykieta: { tekst: 'PIR', dx: -30, dy: 19, kolor: '#b05a12' },
        zasieg: { ksztalt: 'wycinek', r_m: 6, od: 195.5, do: 310.5, przyciecie: 'biuro', kolor: '#f4a261', krycie: 0.13 },
        opis: 'Pod sufitem, przy drzwiach — po stronie zawiasów, obok szafy. Szkło nie przepuszcza podczerwieni: przy zamkniętych drzwiach przesuwnych czujka nie widzi sypialni.',
        uwagi: 'Sypialnia nie ma własnej czujki — przewodowej nie będzie, ewentualnie bezprzewodowa.' },
      { typ: 'urzadzenie', id: 'kontaktron-wejscie', warstwy: ['bezpieczenstwo'], status: 'istnieje',
        nazwa: 'Kontaktron — drzwi wejściowe', xy: [612, 263], symbol: 'kwadrat', kolor: '#7b2cbf', obrys: '#fff', rozmiar: 7,
        opis: 'Wejście alarmowe; drzwi mają też zamek Nuki.' },
      { typ: 'urzadzenie', id: 'kontaktron-lazienka', warstwy: ['bezpieczenstwo'], status: 'istnieje', pomieszczenie: 'lazienka',
        nazwa: 'Kontaktron — drzwi łazienki', xy: [706, 315], symbol: 'kwadrat', kolor: '#7b2cbf', obrys: '#fff', rozmiar: 7,
        opis: 'Na drzwiach łazienki.' },
      { typ: 'urzadzenie', id: 'kontaktron-balkon', warstwy: ['bezpieczenstwo'], status: 'istnieje', pomieszczenie: 'salon',
        nazwa: 'Kontaktron — drzwi balkonowe', model: 'Aqara', xy: [900, 581], symbol: 'kwadrat', kolor: '#7b2cbf', obrys: '#fff', rozmiar: 7,
        opis: 'Na drzwiach balkonowych.' },
      { typ: 'urzadzenie', id: 'nuki', warstwy: ['bezpieczenstwo'], status: 'istnieje',
        nazwa: 'Zamek Nuki', model: 'odcisk palca / klawiatura', xy: [598, 273], symbol: 'kwadrat', kolor: '#37474f', obrys: '#fff', rozmiar: 7,
        opis: 'Zamek drzwi wejściowych. Alfred nigdy go nie otwiera ani nie odryglowuje — twarda blokada (pkt 1.4).',
        linki: [L('DESIGN.md — pkt 1.4', DESIGN)] },
      { typ: 'urzadzenie', id: 'tapo', warstwy: ['bezpieczenstwo', 'prywatnosc'], status: 'istnieje',
        nazwa: 'Kamera TP-Link Tapo', xy: [128, 420], symbol: 'kamera', kierunek: 36, kolor: '#c3ccd4', obrys: '#56636f', rozmiar: 14,
        etykieta: { tekst: 'Tapo (klatki i dźwięk)', dx: 55, dy: -26, kolor: '#56636f' },
        opis: 'Na blacie biurka, w rogu pokoju od strony sypialni. Odizolowana sieciowo (VLAN). Nagrania z dźwiękiem w QVR Pro na QNAP-ie (kopia na Newtonie). Alfred bierze z niej pojedyncze klatki do identyfikacji osób (etap 1) oraz dźwięk do poleceń i transkrypcji (A8).' },
      { typ: 'urzadzenie', id: 'dahua', warstwy: ['bezpieczenstwo'], status: 'istnieje', orientacyjnie: true,
        nazwa: 'Kamera Dahua — korytarz kamienicy', xy: [585, 190], symbol: 'kamera', kierunek: -57, kolor: '#eeeeee', obrys: '#7f1d1d', rozmiar: 15,
        etykieta: { tekst: 'Dahua (korytarz)', dx: -50, dy: -6, kolor: '#7f1d1d' },
        opis: 'Poza mieszkaniem, na suficie korytarza kamienicy, bez mikrofonu. Patrzy na drzwi wejściowe pod kątem ok. 30° od ich osi i rozpoznaje twarze osób przychodzących i wychodzących. Sąsiedzi pod drzwiami są Obcymi — bez tożsamości, chyba że są zarejestrowanymi gośćmi.',
        uwagi: 'Na planie położenie umowne. Nagrania: propozycja — tylko zdarzenia przy naszych drzwiach, z maską prywatności na resztę korytarza.',
        linki: [L('DESIGN.md — pkt 1.6 i 2.2', DESIGN), L('DESIGN-domofon.md', DOMOFON)] },
      { typ: 'urzadzenie', id: 'unifon', warstwy: ['bezpieczenstwo'], status: 'istnieje',
        nazwa: 'Unifon domofonu', model: 'ACO INS-UP720B', xy: [575, 286], symbol: 'kwadrat', kolor: '#6d4c41', obrys: '#fff', rozmiar: 7,
        etykieta: { tekst: 'unifon ACO', dx: -50, dy: 16, kolor: '#5d4037' },
        opis: 'Przy drzwiach wejściowych, po lewej patrząc od wewnątrz. Dzwoni tylko przy wywołaniu z kasety przy wejściu do budynku.',
        uwagi: 'Docelowo moduł ESPHome: wykrywanie wywołania i otwieranie drzwi klatki przez domownika w aplikacji HA — nigdy przez Alfreda.',
        linki: [L('DESIGN-domofon.md', DOMOFON)] },
      { typ: 'urzadzenie', id: 'dzwonek', warstwy: ['bezpieczenstwo'], status: 'istnieje',
        nazwa: 'Przycisk dzwonka przy drzwiach', xy: [566, 229], symbol: 'kolo', kolor: '#6d4c41', obrys: '#fff', rozmiar: 7,
        etykieta: { tekst: 'przycisk dzwonka (w HA)', dx: -52, dy: -16, kolor: '#5d4037' },
        opis: 'Od strony korytarza, po prawej stronie drzwi (stojąc na zewnątrz). Jest w Home Assistant, ale dziś nic nie uruchamia — decyzja o działaniu odłożona.',
        linki: [L('DESIGN-domofon.md', DOMOFON)] },
      { typ: 'notatka', id: 'nota-szklo', warstwy: ['bezpieczenstwo', 'prywatnosc'], nazwa: 'Szklana ścianka loftowa',
        xy: [270, 500], dx: 62, dy: -6, tekst: 'szkło blokuje podczerwień', kolor: '#6d4c41',
        opis: 'Szklana ścianka z podwójnymi drzwiami przesuwnymi: czujka PIR w biurze nie widzi sypialni, a czujniki mmWave widzą przez szkło, więc trzeba wykluczyć strefy.' },

      // ---------------- Czujniki ----------------
      { typ: 'urzadzenie', id: 'temp-salon', warstwy: ['czujniki'], status: 'istnieje',
        nazwa: 'Temperatura i wilgotność — salon', model: 'Aqara', xy: [560, 585],
        symbol: 'litera', litera: 'T', kolor: '#fff', obrys: '#c0392b', rozmiar: 10,
        opis: 'Na małym okrągłym stoliku między szafką RTV a narożnikiem.' },
      { typ: 'urzadzenie', id: 'temp-dziecko', warstwy: ['czujniki'], status: 'istnieje',
        nazwa: 'Temperatura i wilgotność — pokój Romka', model: 'Aqara', xy: [345, 341],
        symbol: 'litera', litera: 'T', kolor: '#fff', obrys: '#c0392b', rozmiar: 10,
        opis: 'Na boku szafy od strony drzwi.' },
      { typ: 'urzadzenie', id: 'temp-sypialnia', warstwy: ['czujniki'], status: 'istnieje',
        nazwa: 'Temperatura i wilgotność — sypialnia', model: 'Aqara', xy: [180, 445],
        symbol: 'litera', litera: 'T', kolor: '#fff', obrys: '#c0392b', rozmiar: 10,
        opis: 'Na komodzie (osobny od biura).' },
      { typ: 'urzadzenie', id: 'temp-biuro', warstwy: ['czujniki'], status: 'istnieje',
        nazwa: 'Temperatura i wilgotność — biuro', model: 'Aqara', xy: [342, 611],
        symbol: 'litera', litera: 'T', kolor: '#fff', obrys: '#c0392b', rozmiar: 10,
        opis: 'Na środku biurka (osobny od sypialni).' },
      { typ: 'urzadzenie', id: 'temp-lazienka', warstwy: ['czujniki'], status: 'istnieje', orientacyjnie: true,
        nazwa: 'Temperatura i wilgotność — łazienka', model: 'Aqara', xy: [850, 228],
        symbol: 'litera', litera: 'T', kolor: '#fff', obrys: '#c0392b', rozmiar: 10,
        opis: 'Położenie do uzupełnienia.' },
      { typ: 'urzadzenie', id: 'temp-schowek', warstwy: ['czujniki'], status: 'istnieje', orientacyjnie: true,
        nazwa: 'Temperatura i wilgotność — schowek', model: 'Aqara', xy: [508, 336],
        symbol: 'litera', litera: 'T', kolor: '#fff', obrys: '#c0392b', rozmiar: 10,
        opis: 'Położenie do uzupełnienia.' },
      { typ: 'urzadzenie', id: 'zalanie-zmywarka', warstwy: ['czujniki'], status: 'istnieje', orientacyjnie: true,
        nazwa: 'Czujnik zalania — pod zmywarką', model: 'Aqara', xy: [922, 425], symbol: 'trojkat', kolor: '#1e88e5', rozmiar: 9,
        etykieta: { tekst: 'zalanie (zmywarka)', dx: -76, dy: -12, kolor: '#1565c0' },
        opis: 'Pilny alarm (F1): komunikat we wszystkich pomieszczeniach, powiadomienia krytyczne na iPhonach i miganie lamp — w każdym trybie.',
        uwagi: 'Położenie zmywarki orientacyjne.' },
      { typ: 'urzadzenie', id: 'zalanie-pralka', warstwy: ['czujniki'], status: 'istnieje',
        nazwa: 'Czujnik zalania — pod pralką', model: 'Aqara', xy: [415, 334], symbol: 'trojkat', kolor: '#1e88e5', rozmiar: 9,
        etykieta: { tekst: 'zalanie (pralka)', dx: -46, dy: -61, kolor: '#1565c0' },
        opis: 'Pod pralką w lewym rogu schowka. Pilny alarm (F1), jak pod zmywarką.' },
      { typ: 'urzadzenie', id: 'dym', warstwy: ['czujniki'], status: 'istnieje',
        nazwa: 'Czujnik dymu', model: 'Aqara', xy: [788, 612], symbol: 'pieciokat', kolor: '#e0e0e0', obrys: '#424242', rozmiar: 10,
        etykieta: { tekst: 'czujnik dymu', dx: -12, dy: 87, kolor: '#424242' },
        opis: 'Obok klimatyzatora. Pilny alarm (F1) — Alfred nie może go wyciszyć ani wyłączyć.',
        uwagi: 'Czujników czadu i gazu nie ma (kocioł gazowy stoi w piwnicy; może później).' },

      // ---------------- Ekrany, głośniki i komputery ----------------
      { typ: 'urzadzenie', id: 'tablet', warstwy: ['interfejsy'], status: 'planowane',
        nazwa: 'Tablet Xiaomi Pad 7', model: 'Fully Kiosk Browser + HA Assist Satellite', xy: [575, 271],
        symbol: 'kwadrat', kolor: '#2e7d32', rozmiar: 10,
        etykieta: { tekst: 'tablet', dx: -52, dy: -17, kolor: '#1b5e20' },
        opis: 'Na ścianie przy drzwiach wejściowych, między drzwiami a szafą. Panel sterowania domem i przednia kamera z rozpoznawaniem twarzy; węzeł audio A1.',
        uwagi: 'Widok osobisty tylko dla rozpoznanego domownika, gdy nikt nie stoi za nim.',
        linki: [L('DESIGN.md — pkt 1.2 (pkt 5) i 2.2', DESIGN)] },
      { typ: 'urzadzenie', id: 'e1001', warstwy: ['interfejsy'], status: 'istnieje',
        nazwa: 'Wyświetlacz e-ink E1001', xy: [672, 268], symbol: 'kwadrat', kolor: '#4a4a4a', obrys: '#fff', rozmiar: 7,
        etykieta: { tekst: 'E1001 (półka)', dx: 15, dy: 36, kolor: '#333333' },
        opis: 'Na półce ściennej przy drzwiach wejściowych, po prawej stronie patrząc od mieszkania. Pogoda i agenda z kalendarza Google, odświeżanie co 15 minut (Larapaper na Dell Wyse). Nie należy do projektu Alfreda — wydarzenia dodane przez Alfreda do kalendarza pojawią się tu same.' },
      { typ: 'urzadzenie', id: 'e1002', warstwy: ['interfejsy'], status: 'istnieje',
        nazwa: 'Wyświetlacz e-ink E1002', xy: [430, 616], symbol: 'kwadrat', kolor: '#4a4a4a', obrys: '#fff', rozmiar: 7,
        etykieta: { tekst: 'E1002', dx: -4, dy: 87, kolor: '#333333' },
        opis: 'Na półce przy biurku, obok Dell Wyse. Pogoda i agenda z kalendarza Google, odświeżanie co 15 minut. Nie należy do projektu Alfreda.' },
      { typ: 'urzadzenie', id: 'ulanzi', warstwy: ['interfejsy'], status: 'istnieje',
        nazwa: 'Matryca LED Ulanzi TC001', xy: [490, 630], symbol: 'kwadrat', kolor: '#ffb703', rozmiar: 8,
        etykieta: { tekst: 'Ulanzi', dx: -38, dy: 6, kolor: '#9a6b00' },
        opis: 'Na szafce RTV. Pokazuje status Alfreda — wykrywanie mowy, tryb prywatny, tryb mieszkania, mówiący Alfred — z webhooków lub MQTT (DESIGN.md pkt 3.3.K). Sama matryca nie należy do projektu Alfreda; status nie zawiera imion ani treści.',
        linki: [L('DESIGN.md — pkt 3.3.K', DESIGN)] },
      { typ: 'urzadzenie', id: 'wyse', warstwy: ['interfejsy'], status: 'istnieje',
        nazwa: 'Dell Wyse J4105', xy: [430, 636], symbol: 'kwadrat', kolor: '#34495e', obrys: '#fff', rozmiar: 7,
        etykieta: { tekst: 'Dell Wyse (półka przy biurku)', dx: 84, dy: 84, kolor: '#34495e' },
        opis: 'Na półce przy biurku. Obsługa e-papieru (Larapaper, poza projektem Alfreda); planowany host węzła audio biura A3 z mikrofonem na biurku.' },
      { typ: 'urzadzenie', id: 'echo-rtv', warstwy: ['interfejsy', 'audio'], status: 'istnieje',
        nazwa: 'Amazon Echo — szafka RTV', xy: [490, 518], symbol: 'kolo', kolor: '#3cc1e6', rozmiar: 9,
        etykieta: { tekst: 'Echo', dx: -24, dy: -12, kolor: '#1d7fa3' },
        opis: 'Dla Alfreda co najwyżej głośnik — bez dostępu do mikrofonu.' },
      { typ: 'urzadzenie', id: 'echo-sypialnia', warstwy: ['interfejsy', 'audio'], status: 'istnieje',
        nazwa: 'Amazon Echo — zagłówek łóżka', xy: [150, 638], symbol: 'kolo', kolor: '#3cc1e6', rozmiar: 9,
        etykieta: { tekst: 'Echo', dx: -6, dy: -36, kolor: '#1d7fa3' },
        opis: 'Na półeczce w zagłówku łóżka. Dla Alfreda co najwyżej głośnik.' },

      // ---------------- Kino domowe ----------------
      { typ: 'urzadzenie', id: 'rtv', warstwy: ['multimedia'], status: 'istnieje',
        nazwa: 'Kino domowe — szafka RTV', model: 'Denon AVR-X2800H, kolumny Polk Audio, TV, Octagon SF8008, PS5', xy: [490, 592],
        symbol: 'kwadrat', kolor: '#6a4c93', obrys: '#fff', rozmiar: 8,
        etykieta: { tekst: 'kino domowe', dx: 40, dy: 32, kolor: '#4a3470' },
        opis: 'Z kanału centralnego Denona, przez konwerter z izolacją transformatorową, idzie sygnał wzorcowy do węzła audio A5 — węzeł odejmuje dźwięk telewizora od mikrofonu.',
        linki: [L('Mikrofony i głośniki Alfreda', MIKROFONY)] },
      { typ: 'urzadzenie', id: 'projektor', warstwy: ['multimedia'], status: 'istnieje', orientacyjnie: true,
        nazwa: 'Projektor na windzie sufitowej', xy: [625, 598], symbol: 'romb', kolor: '#6a4c93', rozmiar: 9,
        etykieta: { tekst: 'projektor', dx: 0, dy: 14, kolor: '#4a3470' },
        opis: 'Winda projektora i ekran są sterowane z szafy w schowku. Twarda blokada: winda nie rusza, gdy projektor jest włączony albo stygnie.',
        uwagi: 'Położenie na planie orientacyjne.' },
      { typ: 'urzadzenie', id: 'ekran', warstwy: ['multimedia'], status: 'istnieje', orientacyjnie: true,
        nazwa: 'Ekran projekcyjny', xy: [505, 573],
        rysunek: [{ p: 'line', x1: 505, y1: 518, x2: 505, y2: 628, stroke: '#6a4c93', sw: 3, dash: '6 3' }],
        opis: 'Opuszczany przed ścianą RTV; sterowany z szafy w schowku.',
        uwagi: 'Położenie na planie orientacyjne.' },

      // ---------------- Oświetlenie, ogrzewanie i klimatyzacja ----------------
      { typ: 'urzadzenie', id: 'klimatyzator', warstwy: ['ogrzewanie', 'instalacje'], status: 'istnieje',
        nazwa: 'Klimatyzator AUX', model: 'jednostka wewnętrzna', xy: [805, 604],
        rysunek: [
          { p: 'rect', x1: 799, y1: 582, x2: 811, y2: 626, fill: '#eef4f9', stroke: '#5b7c99', sw: 1.1, dash: '3 2' },
          { p: 'strzalka', x1: 797, y1: 604, x2: 768, y2: 604, stroke: '#8fb3cf', sw: 1.3 }
        ],
        etykieta: { tekst: 'klimatyzator', dx: -22, dy: 30, kolor: '#5b7c99' },
        opis: 'Pod sufitem, na środku ściany pod kamerą Reolink, nad narożnikiem stołu. Sterowanie przez Home Assistant w dozwolonych zakresach (pkt 1.4).',
        uwagi: 'Ruchome żaluzje: w czujnikach mmWave do wykluczenia strefą.' },
      { typ: 'urzadzenie', id: 'hue-1', warstwy: ['oswietlenie'], status: 'istnieje',
        nazwa: 'Kinkiet Philips Hue RGB — lewe stanowisko', xy: [305, 643], symbol: 'kinkiet', kierunek: 90, kolor: '#ffd60a', obrys: '#9a7d00', rozmiar: 12,
        etykieta: { tekst: 'kinkiety Hue', dx: 36, dy: 22, kolor: '#7a6400' },
        opis: 'Na ścianie nad biurkiem. Podczas wideorozmowy Alfred potwierdza polecenia mignięciem światła (pkt 1.10).' },
      { typ: 'urzadzenie', id: 'hue-2', warstwy: ['oswietlenie'], status: 'istnieje',
        nazwa: 'Kinkiet Philips Hue RGB — prawe stanowisko', xy: [378, 643], symbol: 'kinkiet', kierunek: 90, kolor: '#ffd60a', obrys: '#9a7d00', rozmiar: 12,
        opis: 'Na ścianie nad biurkiem.' },
      { typ: 'urzadzenie', id: 'grzejnik-lazienka', warstwy: ['ogrzewanie'], status: 'istnieje',
        nazwa: 'Grzejnik łazienkowy', model: 'obieg CO + grzałka elektryczna', xy: [838, 295],
        rysunek: [{ p: 'rect', x1: 823.6, y1: 293, x2: 852.1, y2: 297, fill: '#f7c6dc', stroke: '#d63384', sw: 1 }],
        opis: 'Podłączony do centralnego ogrzewania (kocioł Viessmann w piwnicy); ma też grzałkę elektryczną włączaną gniazdkiem Aqara — dogrzewanie łazienki i suszenie ręczników poza sezonem grzewczym. Sterowanie z Home Assistant, poza Alfredem.',
        linki: [L('DESIGN.md — pkt 2.2 i 2.3', DESIGN)] },
      { typ: 'urzadzenie', id: 'gniazdko-grzejnik', warstwy: ['ogrzewanie', 'instalacje'], status: 'istnieje', orientacyjnie: true,
        nazwa: 'Gniazdko Aqara — grzałka grzejnika', model: 'Aqara (Home Assistant)', xy: [860, 291],
        symbol: 'kwadrat', kolor: '#fff', obrys: '#d63384', rozmiar: 7,
        etykieta: { tekst: 'gniazdko Aqara', dx: 40, dy: 34, kolor: '#a4245f' },
        opis: 'Włącza grzałkę elektryczną grzejnika w łazience. Sterowanie z Home Assistant — poza Alfredem.',
        uwagi: 'Położenie gniazdka orientacyjne.',
        linki: [L('DESIGN.md — pkt 2.2', DESIGN)] },

      // ---------------- Instalacje i sieć ----------------
      { typ: 'urzadzenie', id: 'szafa-sterownicza', warstwy: ['instalacje'], status: 'istnieje', orientacyjnie: true,
        nazwa: 'Szafa sterownicza i teletechniczna', model: 'QNAP TS-453D · PLC · Kincony T16M · router · switche',
        xy: [455, 316], symbol: 'rack', kolor: '#546e7a', rozmiar: 12,
        etykieta: { tekst: 'QNAP · PLC · Kincony\nrouter · switche', dx: 0, dy: 24, kolor: '#455a64', size: 6.4 },
        opis: 'QNAP TS-453D (Home Assistant z MCP, Jellyfin, rejestrator QVR Pro — nagrania kamer z dźwiękiem), sterownik PLC alarmu (Modbus RTU/TCP), Kincony T16M (oświetlenie), sterowanie windą projektora i ekranem, router (1 Gb/s / 300 Mb/s), switche zarządzalne, rozdzielnia sieciowa z patchpanelem, główna rozdzielnia elektryczna z pomiarem energii na 3 fazach, Access Point Wi-Fi. QNAP i sieć na UPS.',
        uwagi: 'Układ urządzeń w schowku orientacyjny.',
        linki: [L('DESIGN.md — pkt 2.2', DESIGN)] },
      { typ: 'urzadzenie', id: 'brix', warstwy: ['instalacje'], status: 'istnieje', orientacyjnie: true,
        nazwa: 'Gigabyte Brix J3160', xy: [480, 300], symbol: 'kwadrat', kolor: '#78909c', obrys: '#fff', rozmiar: 7,
        opis: 'Dziś bez roli (2 porty USB, cichy).',
        uwagi: 'Propozycja: host węzła audio A5 przy szafce RTV.' },
      { typ: 'urzadzenie', id: 'pralka', warstwy: ['instalacje'], status: 'istnieje',
        nazwa: 'Pralka', xy: [415, 334],
        rysunek: [
          { p: 'rect', x1: 399, y1: 317, x2: 431, y2: 351, rx: 2, fill: '#fafafa', stroke: '#78909c', sw: 1 },
          { p: 'circle', cx: 415, cy: 334, r: 10, fill: 'none', stroke: '#90a4ae', sw: 1 }
        ],
        opis: 'W lewym rogu schowka, tuż za drzwiami; pod nią czujnik zalania.' },
      { typ: 'urzadzenie', id: 'zmywarka', warstwy: ['instalacje'], status: 'istnieje', orientacyjnie: true,
        nazwa: 'Zmywarka', xy: [921, 425],
        rysunek: [{ p: 'grupa', cx: 921, cy: 425, rot: -7.3, items: [
          { p: 'rect', x1: 908, y1: 412, x2: 934, y2: 438, rx: 2, fill: '#fafafa', stroke: '#78909c', sw: 1 },
          { p: 'line', x1: 910, y1: 417, x2: 932, y2: 417, stroke: '#90a4ae', sw: 0.8 }
        ] }],
        opis: 'W zabudowie kuchennej; pod nią czujnik zalania.' },

      // ---------------- Czujniki mmWave (propozycja) ----------------
      { typ: 'urzadzenie', id: 'M1', warstwy: ['mmwave'], status: 'propozycja',
        nazwa: 'M1 — mmWave, sypialnia', model: 'Everything Presence Pro', xy: [182, 640],
        symbol: 'kolo', kolor: MMW, obrys: '#fff', rozmiar: 13,
        etykieta: { tekst: 'M1', dx: 0, dy: 19, kolor: '#0b3d36', bold: true, ramka: true, size: 9 },
        zasieg: { ksztalt: 'wycinek', r_m: 4.0, od: 30, do: 150, przyciecie: 'sypialnia', kolor: MMW_ZASIEG, krycie: 0.24, rozlanie: ['biuro', 'dziecko'] },
        opis: 'Ściana zewnętrzna nad wezgłowiem łóżka, ok. 1,6–1,8 m; skierowany w stronę ściany z pokojem dziecka, lekko w dół. Obejmuje łóżko (każdą stronę osobno) i resztę sypialni.',
        uwagi: 'Przez szkło widzi biuro, a na końcu zasięgu skraj pokoju dziecka — te obszary trzeba wykluczyć strefami.',
        linki: [L('Czujniki mmWave', MMWAVE)] },
      { typ: 'urzadzenie', id: 'M2', warstwy: ['mmwave'], status: 'propozycja',
        nazwa: 'M2 — mmWave, biuro', model: 'Everything Presence Pro', xy: [444, 640],
        symbol: 'kolo', kolor: MMW, obrys: '#fff', rozmiar: 13,
        etykieta: { tekst: 'M2', dx: 0, dy: 19, kolor: '#0b3d36', bold: true, ramka: true, size: 9 },
        zasieg: { ksztalt: 'wycinek', r_m: 4.5, od: 75, do: 195, przyciecie: 'biuro', kolor: MMW_ZASIEG, krycie: 0.24, rozlanie: ['sypialnia', 'dziecko'] },
        opis: 'Narożnik przy regale 70×50, ok. 2,0 m; po przekątnej, w stronę drzwi do biura. Obejmuje oba stanowiska przy biurku (każde osobno), drzwi do biura i drzwi przesuwne.',
        uwagi: 'Przez szkło widzi sypialnię, a przez ścianę z dziurawki część pokoju dziecka — do wykluczenia.',
        linki: [L('Czujniki mmWave', MMWAVE)] },
      { typ: 'urzadzenie', id: 'M3', warstwy: ['mmwave'], status: 'propozycja',
        nazwa: 'M3 — mmWave, pokój Romka', model: 'Everything Presence Pro', xy: [356, 427],
        symbol: 'kolo', kolor: MMW, obrys: '#fff', rozmiar: 13,
        etykieta: { tekst: 'M3', dx: 19, dy: -7, kolor: '#0b3d36', bold: true, ramka: true, size: 9 },
        zasieg: { ksztalt: 'wycinek', r_m: 5.3, od: 68, do: 188, przyciecie: 'dziecko', kolor: MMW_ZASIEG, krycie: 0.24, rozlanie: ['sypialnia', 'biuro', 'schowek'] },
        opis: 'Narożnik przy drzwiach, na ścianie z dziurawki, co najmniej 1,8 m (poza zasięgiem dziecka); po przekątnej, w stronę łóżka i okna. Obejmuje łóżko, biureczko i podłogę.',
        uwagi: 'Skraj wiązki wchodzi do sypialni lub biura oraz do schowka — do wykluczenia; kabel schowany w listwie.',
        linki: [L('Czujniki mmWave', MMWAVE)] },
      { typ: 'urzadzenie', id: 'M4', warstwy: ['mmwave'], status: 'propozycja', pomieszczenie: 'lazienka',
        nazwa: 'M4 — czujnik obecności, łazienka', model: 'Apollo MSR-2', xy: [762, 344],
        symbol: 'kolo', kolor: MMW, obrys: '#fff', rozmiar: 13,
        etykieta: { tekst: 'M4', dx: 0, dy: -19, kolor: '#0b3d36', bold: true, ramka: true, size: 9 },
        zasieg: { ksztalt: 'wycinek', r_m: 3.6, od: 20, do: 140, przyciecie: 'lazienka', kolor: MMW_ZASIEG, krycie: 0.24, rozlanie: ['salon'] },
        opis: 'Ściana g-k od strony salonu, od wewnątrz łazienki, nad umywalką, ok. 2,0–2,2 m; w stronę ścian zewnętrznych. Prysznic walk-in jest ok. 2 m dalej, więc czujnik jest poza strefami mokrymi. Do systemu trafia tylko „zajęta / wolna”.',
        uwagi: 'Skraj wiązki obejmuje przedpokój przy drzwiach łazienki — do wykluczenia; montaż z dala od wody.',
        linki: [L('Czujniki mmWave', MMWAVE)] },
      { typ: 'urzadzenie', id: 'M5', warstwy: ['mmwave'], status: 'propozycja',
        nazwa: 'M5 — mmWave, strefa RTV', model: 'Everything Presence Pro', xy: [483, 548],
        symbol: 'kolo', kolor: MMW, obrys: '#fff', rozmiar: 13,
        etykieta: { tekst: 'M5', dx: -23, dy: 0, kolor: '#0b3d36', bold: true, ramka: true, size: 9 },
        zasieg: { ksztalt: 'wycinek', r_m: 6.0, od: -60, do: 60, przyciecie: 'salon', kolor: MMW_ZASIEG, krycie: 0.24 },
        opis: 'Ściana RTV nad telewizorem, ok. 2,0–2,2 m; w stronę narożnika i stołu. Obejmuje narożnik (także osobę leżącą, którą oparcie zasłania przed kamerą), środek salonu i lewą stronę stołu.',
        linki: [L('Czujniki mmWave', MMWAVE)] },
      { typ: 'urzadzenie', id: 'M6', warstwy: ['mmwave'], status: 'propozycja',
        nazwa: 'M6 — mmWave, aneks i jadalnia', model: 'Everything Presence Pro', xy: [921, 323],
        symbol: 'kolo', kolor: MMW, obrys: '#fff', rozmiar: 13,
        etykieta: { tekst: 'M6', dx: 22, dy: -7, kolor: '#0b3d36', bold: true, ramka: true, size: 9 },
        zasieg: { ksztalt: 'wycinek', r_m: 6.0, od: 165, do: 285, przyciecie: 'salon', kolor: MMW_ZASIEG, krycie: 0.24, rozlanie: ['lazienka', 'balkon'] },
        opis: 'Narożnik nad początkiem zabudowy kuchennej, obok lodówki, ok. 2,3–2,4 m; w stronę stołu i drzwi balkonowych, w dół. Obejmuje zlew, płytę, stół, drzwi balkonowe i przedpokój przy łazience.',
        uwagi: 'Skraj wiązki sięga dolnej części łazienki — do wykluczenia; przez szybę drzwi balkonowych może wykrywać osoby na balkonie (do sprawdzenia).',
        linki: [L('Czujniki mmWave', MMWAVE)] },
      { typ: 'urzadzenie', id: 'M7', warstwy: ['mmwave'], status: 'propozycja',
        nazwa: 'M7 — mmWave, korytarz', model: 'Everything Presence Pro', xy: [530, 366],
        symbol: 'kolo', kolor: MMW, obrys: '#fff', rozmiar: 13,
        etykieta: { tekst: 'M7', dx: -44, dy: 17, kolor: '#0b3d36', bold: true, ramka: true, size: 9 },
        zasieg: { ksztalt: 'wycinek', r_m: 4.0, od: 140, do: 260, przyciecie: 'salon', kolor: MMW_ZASIEG, krycie: 0.24, rozlanie: ['dziecko', 'biuro', 'schowek'] },
        opis: 'Przy końcu szafy przy wejściu, w rogu przy schowku, ok. 2,0 m; w stronę drzwi do pokoju dziecka, biura i schowka. Obejmuje przejścia do pokoi prywatnych.',
        uwagi: 'Wiązka wchodzi do schowka, pokoju dziecka i biura — do wykluczenia; przydaje się głównie wtedy, gdy kamery są wyłączone.',
        linki: [L('Czujniki mmWave', MMWAVE)] },
      { typ: 'notatka', id: 'nota-klimatyzator', warstwy: ['mmwave'], nazwa: 'Strefa wykluczona — klimatyzator',
        xy: [805, 604], kolo_m: 0.55, dx: -70, dy: 44, tekst: 'klimatyzator: wykluczyć strefą', kolor: '#b02a2a',
        opis: 'Ruchome żaluzje klimatyzatora wyglądają dla radaru jak ruch — ten obszar trzeba wykluczyć w czujnikach M5 i M6.' },

      // ---------------- Węzły audio (propozycja) ----------------
      { typ: 'urzadzenie', id: 'A1', warstwy: ['audio'], status: 'planowane',
        nazwa: 'A1 — węzeł audio przy wejściu', model: 'tablet Xiaomi Pad 7', xy: [575, 271],
        symbol: 'kwadrat', kolor: NODE, obrys: '#fff', rozmiar: 11,
        etykieta: { tekst: 'A1', dx: 0, dy: 24, kolor: NODE, bold: true, ramka: true, size: 9 },
        zasieg: { ksztalt: 'kolo', r_m: 3.0, przyciecie: 'salon', kolor: NODE, krycie: 0.14, obrys: true },
        opis: '4 mikrofony i głośniki tabletu; wykrywanie mowy i słowa „Alfred” na Newtonie.',
        linki: [L('Mikrofony i głośniki Alfreda', MIKROFONY)] },
      { typ: 'urzadzenie', id: 'A2', warstwy: ['audio'], status: 'propozycja',
        nazwa: 'A2 — stół jadalny', model: 'Jabra Speak2 40 + Raspberry Pi Zero 2 W', xy: [771, 560],
        symbol: 'kolo', kolor: NODE, obrys: '#fff', rozmiar: 12,
        etykieta: { tekst: 'A2', dx: 0, dy: -24, kolor: NODE, bold: true, ramka: true, size: 9 },
        zasieg: { ksztalt: 'kolo', r_m: 2.3, przyciecie: 'salon', kolor: NODE, krycie: 0.14, obrys: true },
        opis: 'Mikrofon konferencyjny na stole, Raspberry Pi pod blatem; ciągły nasłuch. Zasięg do 2,3 m (dane producenta) — płyta, zlew i strefa RTV są dalej (linie odległości).',
        linki: [L('Mikrofony i głośniki Alfreda', MIKROFONY)] },
      { typ: 'urzadzenie', id: 'A3', warstwy: ['audio'], status: 'propozycja',
        nazwa: 'A3 — biuro', model: 'Jabra Speak2 40 + Dell Wyse', xy: [342, 612],
        symbol: 'kolo', kolor: NODE, obrys: '#fff', rozmiar: 12,
        etykieta: { tekst: 'A3', dx: 0, dy: -24, kolor: NODE, bold: true, ramka: true, size: 9 },
        zasieg: { ksztalt: 'kolo', r_m: 2.3, przyciecie: 'biuro', kolor: NODE, krycie: 0.14, obrys: true },
        opis: 'Na biurku między stanowiskami. Podczas wideorozmowy węzeł wstrzymuje wysyłanie dźwięku, a słowo „Alfred” wykrywa lokalnie Wyse.',
        linki: [L('Mikrofony i głośniki Alfreda', MIKROFONY), L('DESIGN.md — pkt 1.10', DESIGN)] },
      { typ: 'urzadzenie', id: 'A4', warstwy: ['audio'], status: 'propozycja',
        nazwa: 'A4 — aneks kuchenny', model: 'Home Assistant Voice', xy: [925, 440],
        symbol: 'romb', kolor: NODE, obrys: '#fff', rozmiar: 9,
        etykieta: { tekst: 'A4', dx: -29, dy: 0, kolor: NODE, bold: true, ramka: true, size: 9 },
        zasieg: { ksztalt: 'kolo', r_m: 3.0, przyciecie: 'salon', kolor: NODE, krycie: 0.14, obrys: true },
        opis: 'Satelita na ESP32, bez komputera-hosta.',
        linki: [L('Mikrofony i głośniki Alfreda', MIKROFONY)] },
      { typ: 'urzadzenie', id: 'A5', warstwy: ['audio'], status: 'propozycja',
        nazwa: 'A5 — szafka RTV', model: 'ReSpeaker XVF3800 + Brix', xy: [490, 540],
        symbol: 'szesciokat', kolor: NODE, obrys: '#fff', rozmiar: 12,
        etykieta: { tekst: 'A5', dx: 29, dy: 0, kolor: NODE, bold: true, ramka: true, size: 9 },
        zasieg: { ksztalt: 'kolo', r_m: 4.0, przyciecie: 'salon', kolor: NODE, krycie: 0.14, obrys: true },
        opis: 'Macierz mikrofonów z sygnałem wzorcowym z Denona — usuwa dźwięk telewizora z mikrofonu.',
        linki: [L('Mikrofony i głośniki Alfreda', MIKROFONY)] },
      { typ: 'urzadzenie', id: 'A6', warstwy: ['audio'], status: 'propozycja',
        nazwa: 'A6 — sypialnia', model: 'Home Assistant Voice', xy: [215, 638],
        symbol: 'romb', kolor: NODE, obrys: '#fff', rozmiar: 9,
        etykieta: { tekst: 'A6', dx: 0, dy: -26, kolor: NODE, bold: true, ramka: true, size: 9 },
        zasieg: { ksztalt: 'kolo', r_m: 3.0, przyciecie: 'sypialnia', kolor: NODE, krycie: 0.14, obrys: true },
        opis: 'Na półeczce w zagłówku łóżka; ciągły nasłuch, fizyczny wyłącznik mikrofonu.',
        linki: [L('Mikrofony i głośniki Alfreda', MIKROFONY)] },
      { typ: 'strefa', id: 'bez-mikrofonow', warstwy: ['audio', 'prywatnosc'], nazwa: 'Bez mikrofonów',
        pomieszczenia: ['lazienka'], wzor: 'krata', kolor: '#8a8a8a',
        etykiety: [{ xy: [868, 291], t: 'bez mikrofonów' }],
        opis: 'Łazienka nie ma mikrofonów Alfreda; czujnik obecności podaje tylko „zajęta / wolna”.' },
      { typ: 'urzadzenie', id: 'A7', warstwy: ['audio'], status: 'planowane',
        nazwa: 'A7 — mikrofon kamery Reolink (salon)', model: 'strumień dźwięku RTSP z kamery', xy: [808, 567],
        symbol: 'kamera', kierunek: 118, kolor: NODE, obrys: '#0b3a8f', rozmiar: 15,
        etykieta: { tekst: 'A7', dx: 22, dy: 20, kolor: NODE, bold: true, ramka: true, size: 9 },
        zasieg: { ksztalt: 'kolo', r_m: 4.0, przyciecie: 'salon', kolor: NODE, krycie: 0.10, obrys: true },
        opis: 'Źródło pomocnicze: słowo „Alfred” i polecenia, przy stole i drzwiach balkonowych także transkrypcja (od etapu 3). Pasmo 8–16 kHz, opóźnienie strumienia i brak usuwania echa — jakość do sprawdzenia.',
        linki: [L('Mikrofony i głośniki Alfreda', MIKROFONY), L('DESIGN.md — pkt 3.3.C', DESIGN)] },
      { typ: 'urzadzenie', id: 'A8', warstwy: ['audio'], status: 'planowane',
        nazwa: 'A8 — mikrofon kamery Tapo (pokój Romka)', model: 'strumień dźwięku RTSP z kamery', xy: [128, 420],
        symbol: 'kamera', kierunek: 36, kolor: NODE, obrys: '#0b3a8f', rozmiar: 14,
        etykieta: { tekst: 'A8', dx: 26, dy: 4, kolor: NODE, bold: true, ramka: true, size: 9 },
        zasieg: { ksztalt: 'kolo', r_m: 3.5, przyciecie: 'dziecko', kolor: NODE, krycie: 0.10, obrys: true },
        opis: 'Słowo „Alfred”, polecenia (np. „Alfred, zgaś światło”) i ciągła transkrypcja (od etapu 3). Kamera nie odtwarza głosu Alfreda — odpowiedź gra najbliższy głośnik albo zegarek.',
        linki: [L('Mikrofony i głośniki Alfreda', MIKROFONY), L('DESIGN.md — pkt 3.3.C', DESIGN)] },
      { typ: 'linia', id: 'odl-plyta', warstwy: ['audio'], nazwa: 'Odległość od stołu do płyty',
        od: [771, 560], do: [931, 489.5], tekst: '≈ 3,0 m', t: 0.5, dx: 0, dy: -10 },
      { typ: 'linia', id: 'odl-zlew', warstwy: ['audio'], nazwa: 'Odległość od stołu do zlewu',
        od: [771, 560], do: [916.5, 383.5], tekst: '≈ 3,9 m', t: 0.4, dx: -20, dy: 0 },
      { typ: 'linia', id: 'odl-rtv', warstwy: ['audio'], nazwa: 'Odległość od stołu do RTV',
        od: [771, 560], do: [494, 577], tekst: '≈ 4,8 m', t: 0.5, dx: 0, dy: -10 },

      // ---------------- Prywatność ----------------
      { typ: 'strefa', id: 'cisza-wideo', warstwy: ['prywatnosc'], nazwa: 'Cisza podczas wideorozmowy przy biurku',
        pomieszczenia: ['biuro', 'sypialnia'], wzor: 'kreski', kolor: '#8e44ad',
        etykiety: [{ xy: [352, 572], t: 'wideorozmowa: cisza', kolor: PRYW }],
        opis: 'Gdy przy biurku trwa wideorozmowa, węzeł biura wstrzymuje wysyłanie dźwięku, wypowiedzi rozmawiającego nie trafiają do L1 ani L2, a Alfred nie mówi w biurze ani w sypialni za szklaną ścianką. Odpowiedzi idą na zegarek albo Signal (pkt 1.10).',
        linki: [L('DESIGN.md — pkt 1.10', DESIGN)] },
      { typ: 'notatka', id: 'nota-tablet', warstwy: ['prywatnosc'], nazwa: 'Widok osobisty na tablecie',
        xy: [575, 271], dx: 96, dy: 30, tekst: 'widok osobisty tylko\nprzy rozpoznanej twarzy', kolor: PRYW,
        opis: 'Kalendarz i prywatny układ panelu tylko wtedy, gdy kamera tabletu rozpoznaje twarz domownika, a za nim nikt nie stoi. Przy gościach — tylko dane wspólne (pkt 1.2, pkt 5).' },
      { typ: 'notatka', id: 'nota-romek', warstwy: ['prywatnosc'], nazwa: 'Sen Romka i ciche godziny',
        xy: [250, 318], dx: 0, dy: 0, tekst: 'drzwi zamknięte, gdy Romek śpi\n— ciche godziny (F4)', kolor: PRYW,
        opis: 'Gdy Romek śpi: niższa głośność przy jego pokoju, bez dżingli, odpowiedzi na zegarek (F4).' }
    ]
  };

  // ---------------- Warstwy z warstwy.js (generowane z docs/plan/warstwy.json) ----------------
  var PW = window.PLAN_WARSTWY;
  var P = window.PLAN_DANE;
  if (!PW) return;

  var NAZWY_POM = { salon: 'salon z aneksem', dziecko: 'pokój Romka', lazienka: 'łazienka', sypialnia: 'sypialnia',
    biuro: 'biuro', schowek: 'schowek' };

  function srodek(lista) {
    var x = 0, y = 0;
    lista.forEach(function (p) { x += p[0]; y += p[1]; });
    return [x / lista.length, y / lista.length];
  }

  // Łazienka (meble): stelaż WC z miską, dwie szafki, umywalka, szkło prysznica walk-in, grzejnik
  var LZ = PW.lazienka;
  var SAN = { fill: '#fff', stroke: '#8a8a8a', sw: 0.8 };
  function prost(b, styl) {
    return Object.assign({ p: 'rect', x1: b[0], y1: b[1], x2: b[2], y2: b[3] }, styl || SAN);
  }
  P.meble.push(
    prost(LZ.stelaz),
    { p: 'text', x: (LZ.stelaz[0] + LZ.stelaz[2]) / 2, y: (LZ.stelaz[1] + LZ.stelaz[3]) / 2, t: 'stelaż WC', size: 5 },
    { p: 'ellipse', cx: LZ.wc.cx, cy: LZ.wc.cy, rx: LZ.wc.rx, ry: LZ.wc.ry, fill: '#fff', stroke: '#8a8a8a', sw: 0.8 },
    { p: 'text', x: LZ.wc.cx, y: LZ.wc.cy, t: 'WC', size: 5.6 },
    prost(LZ.umywalka),
    { p: 'ellipse', cx: (LZ.umywalka[0] + LZ.umywalka[2]) / 2, cy: (LZ.umywalka[1] + LZ.umywalka[3]) / 2 + 1,
      rx: (LZ.umywalka[2] - LZ.umywalka[0] - 10) / 2, ry: (LZ.umywalka[3] - LZ.umywalka[1] - 7) / 2,
      fill: '#dfe9f3', stroke: '#a9bccd', sw: 0.6 },
    { p: 'text', x: (LZ.umywalka[0] + LZ.umywalka[2]) / 2, y: LZ.umywalka[1] - 6, t: 'umywalka', size: 5.6 },
    { p: 'line', x1: LZ.prysznic.szklo[0][0], y1: LZ.prysznic.szklo[0][1], x2: LZ.prysznic.szklo[1][0],
      y2: LZ.prysznic.szklo[1][1], stroke: K.szklo, sw: 2.2 },
    { p: 'text', x: LZ.prysznic.etykieta[0], y: LZ.prysznic.etykieta[1], t: 'prysznic\nwalk-in', size: 6 },
    prost(LZ.grzejnik, { fill: '#f7c6dc', stroke: '#d63384', sw: 0.9 }),
    { p: 'text', x: (LZ.grzejnik[0] + LZ.grzejnik[2]) / 2, y: LZ.grzejnik[1] - 6, t: 'grzejnik', size: 5.6, color: '#a4245f' }
  );
  LZ.szafki.forEach(function (b) {
    P.meble.push(prost(b), { p: 'text', x: (b[0] + b[2]) / 2, y: (b[1] + b[3]) / 2, t: 'szafka', size: 5.6 });
  });

  // Wymiary z planu PDF
  var KOLOR_WYM = { sciana: '#1f4fd8', otwor: '#1c8a3a', uzytkownik: '#b00020' };
  var RODZAJ_WYM = { sciana: 'ściana', otwor: 'otwór okienny lub drzwiowy', uzytkownik: 'wymiar dopisany przez Przemka' };
  PW.wymiary.forEach(function (w) {
    P.elementy.push({ typ: 'wymiar', id: w.id, warstwy: ['wymiary'], rodzaj: w.rodzaj, kolor: KOLOR_WYM[w.rodzaj],
      nazwa: 'Wymiar ' + w.tekst + ' cm', tekst: w.tekst, p1: w.p1, p2: w.p2, e1: w.e1, e2: w.e2, t: w.t, rot: w.rot,
      xy: [(w.p1[0] + w.p2[0]) / 2, (w.p1[1] + w.p2[1]) / 2],
      opis: (w.opis ? w.opis + ' ' : '') + 'Z planu PDF (str. 1): ' + RODZAJ_WYM[w.rodzaj] + '.' });
  });

  // Punkty świetlne: oczka (grupami według pomieszczeń) i lampy wiszące
  Object.keys(PW.oczka).forEach(function (pom) {
    var lista = PW.oczka[pom];
    P.elementy.push({ typ: 'punkty', id: 'oczka-' + pom, warstwy: ['oswietlenie'], status: 'istnieje', pomieszczenie: pom,
      nazwa: 'Oczka fi60 — ' + NAZWY_POM[pom] + ' (' + lista.length + ' szt.)', symbol: 'oczko', rozmiar: 7,
      punkty: lista, xy: srodek(lista),
      opis: 'Oprawy wpuszczane w sufit podwieszany z płyt g-k. Położenie orientacyjne (ze szkicu Przemka).' });
  });
  var GDZIE_LAMPA = { salon: 'nad stołem jadalnym', dziecko: 'w pokoju Romka', sypialnia: 'w sypialni' };
  PW.lampy.forEach(function (l) {
    P.elementy.push({ typ: 'urzadzenie', id: 'lampa-' + l.pomieszczenie, warstwy: ['oswietlenie'], status: 'istnieje',
      pomieszczenie: l.pomieszczenie, nazwa: 'Lampa wisząca — ' + NAZWY_POM[l.pomieszczenie], xy: l.xy,
      symbol: 'lampa', rozmiar: 11,
      opis: 'Lampa wisząca ' + (GDZIE_LAMPA[l.pomieszczenie] || '') + ', z sufitu podwieszanego. Położenie orientacyjne (ze szkicu Przemka).' });
  });

  // Pętle ogrzewania podłogowego
  var PETLA = {
    tradycyjna: { kolor: '#e4572e', dash: '6 3', podpis: '~7 cm', nazwa: 'tradycyjna',
      opis: 'Podłogówka tradycyjna: rury w jastrychu, ok. 7 cm pod posadzką.' },
    frezowana: { kolor: '#7b2cbf', dash: '2 2', podpis: '~2 cm', nazwa: 'frezowana',
      opis: 'Podłogówka frezowana: rury w rowkach wyfrezowanych w wylewce, przykryte wylewką samopoziomującą — ok. 2 cm pod posadzką. Nie wiercić w podłodze (progi, meble, listwy).' }
  };
  PW.petle.forEach(function (p) {
    var t = PETLA[p.typ];
    P.elementy.push({ typ: 'obszar', id: 'petla-' + p.id, warstwy: ['ogrzewanie'], status: 'istnieje',
      nazwa: 'Pętla podłogówki ' + p.id + ' (' + t.nazwa + ')', poly: p.poly, litera: p.id, podpis: t.podpis,
      etykieta: p.etykieta, xy: p.etykieta, kolor: t.kolor, dash: t.dash,
      opis: t.opis + ' Zasilanie z rozdzielacza w kotłowni w piwnicy. Przebieg i granice pętli orientacyjne (ze szkicu Przemka).' });
  });

  // Obszary HPS w otwartej przestrzeni salonu: wartości pomieszczenia domownika w Home Assistant (DESIGN-hps.md, rozdz. 4.1)
  var OBSZAR_HPS = {
    wejscie: { kolor: '#00897b', opis: 'Przy drzwiach wejściowych: przedpokój z szafą, tablet i wejście do łazienki.' },
    salon: { kolor: '#3949ab', opis: 'Reszta otwartej przestrzeni: przejście do pokoju Romka, schowka i biura oraz środek salonu.' },
    rtv: { kolor: '#8e24aa', opis: 'Szafka RTV z telewizorem, narożnik i stolik.' },
    kuchnia: { kolor: '#ef6c00', opis: 'Aneks kuchenny (lodówka, zlew, płyta) i stół jadalny z krzesłami.' }
  };
  (PW.obszary_hps || []).forEach(function (o) {
    var t = OBSZAR_HPS[o.id] || { kolor: '#546e7a', opis: '' };
    P.elementy.push({ typ: 'obszar', id: 'hps-' + o.id, warstwy: ['hps'], status: 'planowane', pomieszczenie: 'salon',
      nazwa: 'Obszar HPS: ' + o.nazwa + ' (' + o.id + ')', poly: o.poly, litera: o.nazwa, gladki: true, rozmiarEtykiety: 10,
      etykieta: o.etykieta, xy: o.etykieta, kolor: t.kolor, dash: '5 3',
      opis: t.opis + ' Wartość „' + o.id + '” encji sensor.hps_<osoba>_pomieszczenie w Home Assistant. Granice orientacyjne, z histerezą ok. 0,3–0,5 m.',
      linki: [L('DESIGN-hps.md — rozdz. 4.1', HPS)] });
  });
})();
