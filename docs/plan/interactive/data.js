/* Data of the interactive apartment plan (index.html).
 *
 * Coordinates: PDF floor plan pixels, the same as in docs/plan/generate_plans.py (y axis pointing down, 1 px ≈ 1.72 cm).
 * Range angles and the "direction" field (cameras, PIR detectors, wall lamps): degrees, 0° = right, 90° = up the drawing
 * (counterclockwise).
 * Device statuses: existing | planned | proposed. The "approximate" field = position still to be confirmed.
 * When moving devices, also update generate_plans.py (PNG images in docs/img).
 * Dimensions, light points, floor heating loops, HPS areas in the living room and the bathroom layout are in layers.js
 * (generated from docs/plan/layers.json) — the code at the end of this file builds elements from them.
 * Texts shown to the user are Polish. The ids of rooms, layers, views and elements are data, not code: they appear
 * in the page address (#widok=…&u=…) and are matched by the search box, so they keep their Polish names.
 */
(function () {
  'use strict';

  var DESIGN = '../../../DESIGN.md';
  var INTERCOM = '../../../DESIGN-domofon.md';
  var HPS = '../../../DESIGN-hps.md';
  var MMWAVE = '../../czujniki-mmwave.md';
  var MICROPHONES = '../../mikrofony.md';
  var ANALYSIS = '../../plan-mieszkania-analiza.md';

  function L(text, href) { return { text: text, href: href }; }

  var C = {
    wall: '#3a3a3a', floor: '#f3e8d6', floorBathroom: '#e3ecf1', floorStorage: '#e7e7e7',
    floorBalcony: '#eeeeee', text: '#2f2f2f', glass: '#45a9d8', wood: '#d8b98e', woodEdge: '#8a6a45',
    wardrobe: '#eadbbf', wardrobeLine: '#b99c70'
  };
  var W = C.wood, WE = C.woodEdge;

  var NODE = '#1f6feb', MMW = '#1d6f65', MMW_RANGE = '#2a9d8f', PRIVACY = '#6c3483';

  function chairs(list, s) {
    return list.map(function (p) { return { p: 'chair', cx: p[0], cy: p[1], s: s || 8 }; });
  }

  window.PLAN_DATA = {
    meta: {
      title: 'Plan mieszkania — Alfred',
      scale: 0.0172,
      origin: [112, 643],
      source: 'Przerysowane z planu PDF z oznaczeniami (docs/plan/zrodla); wymiary w cm — warstwa „Wymiary”.',
      updated: '2026-12-18 (DESIGN.md v2.30)'
    },
    colors: C,
    viewBox: [45, 150, 1005, 600],

    walls: [[67, 212], [500, 212], [500, 232], [675, 232], [675, 187], [950, 187], [1030, 688], [70, 688]],

    rooms: [
      { id: 'dziecko', name: 'Pokój Romka', area: '14,4 m²', label: [250, 372],
        poly: [[112, 247], [362, 247], [362, 358], [392, 358], [392, 430], [112, 430]],
        description: 'Osobne drzwi z korytarza (prawe, otwierane na stronę salonu; zamknięte, gdy Romek śpi); okno w lewej ścianie. Ściana z sypialnią i biurem: cegła dziurawka na sztorc. Łóżko 140×70, szafa 150×65, biureczko 310×45 pod oknem. Podłogówka frezowana (pętla F, ok. 2 cm pod posadzką). Mikrofon kamery Tapo: polecenia i ciągła transkrypcja; z kamery także pojedyncze klatki do identyfikacji osób.' },
      { id: 'sypialnia', name: 'Sypialnia', label: [190, 508],
        poly: [[112, 437], [270, 437], [270, 643], [112, 643]],
        description: 'Część sypialniana pomieszczenia 20 m² (270 cm od ściany z oknem do szklanej ścianki), dostępna wyłącznie przez biuro. Łóżko 180×200 z półeczkami w zagłówku, komoda 85×50. Brak czujki PIR — szkło blokuje podczerwień. Podłogówka frezowana (pętla G, ok. 2 cm pod posadzką).' },
      { id: 'biuro', name: 'Biuro', caption: 'sypialnia + biuro: 20 m²', label: [352, 530],
        poly: [[270, 437], [365, 437], [447, 515], [447, 643], [270, 643]],
        description: 'Część biurowa pomieszczenia 20 m², bez okna. Drzwi w skośnej ścianie od korytarza (prawe, otwierane na stronę salonu); do sypialni szklana ścianka loftowa z podwójnymi drzwiami przesuwnymi. Biurko 245×70 na dwa stanowiska, regały 120×30 i 70×50, szafa 150×60. Podłogówka frezowana (pętla H, ok. 2 cm pod posadzką).' },
      { id: 'lazienka', name: 'Łazienka', area: '6,9 m²', label: [790, 262], floor: 'url(#tile-pattern)',
        poly: [[712, 222], [915, 222], [925, 298], [812, 298], [812, 344], [712, 344]],
        description: 'Drzwi z przedpokoju (prawe, otwierane na stronę salonu); na rzucie bez okna. Ściana z salonem: płyty g-k. Stelaż podtynkowy z WC i dwie szafki przy górnej ścianie, umywalka przy ścianie od strony przedpokoju, prysznic walk-in ze szklaną ścianką w prawej części, grzejnik CO z grzałką elektryczną (gniazdko Aqara). Podłogówka tradycyjna (pętla A). Bez mikrofonów i kamer; czujnik obecności podaje tylko „zajęta / wolna”.' },
      { id: 'schowek', name: 'Schowek', area: '3,1 m²', label: [437, 262], floor: C.floorStorage,
        poly: [[398, 245], [472, 245], [472, 280], [500, 280], [500, 320], [518, 320], [518, 352], [398, 352]],
        description: 'Szafa sterownicza i teletechniczna; pralka w lewym rogu tuż za drzwiami. Drzwi z korytarza (prawe, otwierane na stronę salonu).' },
      { id: 'salon', name: 'Salon z aneksem', area: '46,5 m²', label: [690, 425],
        poly: [[575, 262], [650, 262], [700, 265], [700, 350], [818, 350], [818, 318], [925, 318], [965, 563],
          [812, 563], [812, 645], [480, 645], [480, 505], [462, 490], [405, 432], [398, 420], [398, 358],
          [532, 358], [532, 265], [575, 265]],
        description: 'Open space z aneksem kuchennym i przedpokojem. Wejście w górnej ścianie (drzwi otwierane na zewnątrz, na korytarz kamienicy), dwa okna w dolnej, drzwi balkonowe obok jadalni. Szafa 135×66 przy wejściu, szafka RTV, narożnik 240 + 170, stół 200×105 z 6 krzesłami, zabudowa kuchenna wzdłuż prawej ściany. Podłogówka tradycyjna (pętle B–E).' },
      { id: 'balkon', name: 'Balkon', area: '2,9 m²', label: [918, 640], floor: 'url(#board-pattern)',
        poly: [[848, 600], [985, 600], [998, 685], [848, 685]],
        description: 'Wejście przez drzwi balkonowe z salonu.' }
    ],

    windows: [
      { x1: 67, y1: 275, x2: 112, y2: 380, o: 'v' },
      { x1: 67, y1: 490, x2: 112, y2: 595, o: 'v' },
      { x1: 580, y1: 645, x2: 705, y2: 688, o: 'h' },
      { x1: 748, y1: 645, x2: 793, y2: 688, o: 'h' },
      { x1: 862, y1: 563, x2: 938, y2: 600, o: 'h' }
    ],
    openings: [
      [575, 232, 650, 266], [391, 362, 399, 418], [699, 287, 713, 343], [432, 351, 485, 359],
      { poly: [[416.4, 443.6], [459.2, 487.1], [439.4, 507.8], [395.3, 465.8]] }
    ],
    // Interior doors are right-hand, opening towards the living room; the entrance door opens outwards
    // (into the building corridor).
    // hinge = hinge point, closed = end of the leaf in the closed position, ccw = opens counterclockwise.
    doors: [
      { hinge: [650, 232], closed: [590, 232], angle: 90, ccw: false },          // entrance
      { hinge: [398, 362], closed: [398, 418], angle: 90, ccw: true },           // Romek's room
      { hinge: [700, 343], closed: [700, 287], angle: 90, ccw: true },           // bathroom
      { hinge: [485, 358], closed: [432, 358], angle: 90, ccw: true },           // storage room
      { hinge: [416.4, 443.6], closed: [459.2, 487.1], angle: 90, ccw: true }    // office
    ],
    glass: {
      lines: [[[270, 437], [270, 470]], [[270, 612], [270, 643]]],
      panels: [[265.5, 468, 270.5, 546], [269.5, 535, 274.5, 614]]
    },

    furniture: [].concat(
      [
        // Romek's room
        { p: 'rect', x1: 200, y1: 247, x2: 290, y2: 290, fill: '#fff', stroke: '#8a8a8a', sw: 0.9 },
        { p: 'rect', x1: 226, y1: 250, x2: 287, y2: 287, fill: '#dfe9f3', stroke: '#a9bccd', sw: 0.6 },
        { p: 'rect', x1: 204, y1: 252, x2: 222, y2: 285, rx: 2.3, fill: '#fff', stroke: '#9a9a9a', sw: 0.6 },
        { p: 'text', x: 256, y: 268, t: 'łóżko' },
        { p: 'wardrobe', x1: 318, y1: 247, x2: 362, y2: 338 },
        { p: 'rect', x1: 112, y1: 247, x2: 148, y2: 428, fill: W, stroke: WE, sw: 0.9 },
        { p: 'text', x: 130, y: 300, t: 'biureczko', rot: -90 },
        { p: 'chair', cx: 162, cy: 340, s: 8 },
        // Bedroom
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
        // Office
        { p: 'wardrobe', x1: 278, y1: 437, x2: 365, y2: 472 },
        { p: 'rect', x1: 272, y1: 602, x2: 412, y2: 643, fill: W, stroke: WE, sw: 0.9 },
        { p: 'text', x: 342, y: 631, t: 'biurko (2 stanowiska)', size: 6.9 }
      ],
      chairs([[302, 589], [374, 589]], 9),
      [
        { p: 'rect', x1: 421, y1: 520, x2: 447, y2: 604, fill: W, stroke: WE, sw: 0.9 },
        { p: 'line', x1: 421, y1: 534, x2: 447, y2: 534, stroke: WE, sw: 0.5 },
        { p: 'line', x1: 421, y1: 548, x2: 447, y2: 548, stroke: WE, sw: 0.5 },
        { p: 'line', x1: 421, y1: 562, x2: 447, y2: 562, stroke: WE, sw: 0.5 },
        { p: 'line', x1: 421, y1: 576, x2: 447, y2: 576, stroke: WE, sw: 0.5 },
        { p: 'line', x1: 421, y1: 590, x2: 447, y2: 590, stroke: WE, sw: 0.5 },
        { p: 'text', x: 434, y: 562, t: 'regał', size: 6.6, rot: -90 },
        { p: 'rect', x1: 412, y1: 606, x2: 447, y2: 643, fill: W, stroke: WE, sw: 0.9 },
        // Living room: TV cabinet, corner sofa, coffee table, dining table, wardrobe by the entrance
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
      chairs([[722, 518], [722, 556], [722, 594], [771, 487], [818, 518], [818, 548]]),
      [
        { p: 'wardrobe', x1: 532, y1: 265, x2: 570, y2: 355 },
        // Kitchenette
        { p: 'poly', pts: [[852, 322], [925, 318], [965, 563], [935, 560], [918, 548], [893, 352], [852, 352]], fill: '#d6d6d6', stroke: '#7f7f7f', sw: 0.9 },
        { p: 'rect', x1: 818, y1: 318, x2: 852, y2: 352, fill: '#fbfbfb', stroke: '#7f7f7f', sw: 0.9 },
        { p: 'text', x: 835, y: 335, t: 'lodówka', size: 6 },
        { p: 'group', cx: 916.5, cy: 383.5, rot: -7.3, items: [
          { p: 'rect', x1: 903, y1: 372, x2: 930, y2: 395, rx: 2.3, fill: '#c9d6df', stroke: '#6f8796', sw: 0.8 },
          { p: 'rect', x1: 907.3, y1: 376.1, x2: 925.7, y2: 390.9, rx: 1.7, fill: '#a8c3d6', stroke: '#6f8796', sw: 0.6 }
        ] },
        { p: 'group', cx: 931, cy: 489.5, rot: -7.3, items: [
          { p: 'rect', x1: 916, y1: 476, x2: 946, y2: 503, fill: '#272727', stroke: '#b59400', sw: 0.9 },
          { p: 'circle', cx: 924, cy: 483.7, r: 4.4, stroke: '#8a8a8a', sw: 0.7 },
          { p: 'circle', cx: 938, cy: 483.7, r: 3.5, stroke: '#8a8a8a', sw: 0.7 },
          { p: 'circle', cx: 924, cy: 495.3, r: 3.5, stroke: '#8a8a8a', sw: 0.7 },
          { p: 'circle', cx: 938, cy: 495.3, r: 4.4, stroke: '#8a8a8a', sw: 0.7 }
        ] },
        { p: 'text', x: 888, y: 386, t: 'zlew', size: 6.6, color: '#3f6d8c' },
        { p: 'text', x: 896, y: 490, t: 'płyta', size: 6.6, color: '#7a6400' },
        { p: 'text', x: 935, y: 440, t: 'zabudowa kuchenna', size: 6.6, rot: 82 },
        // Storage room: washing machine in the left corner right behind the door
        { p: 'rect', x1: 399, y1: 317, x2: 431, y2: 351, fill: '#fff', stroke: '#8a8a8a', sw: 0.8 },
        { p: 'circle', cx: 415, cy: 334, r: 10, fill: '#dfe9f3', stroke: '#8a8a8a', sw: 0.6 },
        { p: 'text', x: 415, y: 311, t: 'pralka', size: 6 }
      ]
    ),

    annotations: [
      { p: 'text', x: 614, y: 345, t: 'przedpokój', size: 8.3, italic: true, color: '#6d6d6d' },
      { p: 'text', x: 452, y: 398, t: 'korytarz', size: 8.3, italic: true, color: '#6d6d6d' },
      { p: 'text', x: 862, y: 452, t: 'aneks\nkuchenny', size: 8.3, italic: true, color: '#6d6d6d' },
      { p: 'text', x: 621, y: 213, t: 'WEJŚCIE', size: 8.3, bold: true, color: '#5d4037' },
      { p: 'scalebar', x: 112, y: 718 }
    ],

    layers: [
      { id: 'meble', name: 'Meble', color: '#c9a36b', description: 'Umeblowanie według planu z oznaczeniami (str. 2).' },
      { id: 'opisy', name: 'Opisy', color: '#6b6b6b', description: 'Nazwy i powierzchnie pomieszczeń, opisy stref, podziałka.' },
      { id: 'wymiary', name: 'Wymiary (cm)', color: '#1f4fd8',
        description: 'Wszystkie wymiary z planu PDF (str. 1): niebieskie — ściany, zielone — otwory okienne i drzwiowe; czerwony — 270 cm dopisane przez Przemka (położenie szklanej ścianki). Liczby są z planu, nie z rysunku.',
        legend: [
          { pattern: 'dimension', color: '#1f4fd8', text: 'wymiar ściany (cm)' },
          { pattern: 'dimension', color: '#1c8a3a', text: 'wymiar otworu — okno, drzwi (cm)' },
          { pattern: 'dimension', color: '#b00020', text: '270 cm — od ściany z oknem do szklanej ścianki' }
        ] },
      { id: 'bezpieczenstwo', name: 'Kamery, alarm i wejście', color: '#d62828',
        description: 'Kamera Reolink, czujki PIR alarmu, kontaktrony, zamek Nuki, domofon i dzwonek. Kamera Dahua jest poza mieszkaniem.',
        legend: [
          { symbol: 'camera', color: '#d62828', outline: '#5c0a0a', size: 15, text: 'kamera Reolink 180°' },
          { pattern: 'range', color: '#ff5a5f', text: 'pole widzenia Reolinka (orientacyjnie)' },
          { symbol: 'pir', color: '#f08c2e', outline: '#7a3d00', size: 13, text: 'czujka ruchu PIR alarmu (pod sufitem)' },
          { pattern: 'range', color: '#f4a261', text: 'zasięg PIR: ok. 110–120° (szkło blokuje podczerwień)' },
          { symbol: 'square', color: '#7b2cbf', outline: '#fff', text: 'kontaktron' },
          { symbol: 'square', color: '#37474f', outline: '#fff', text: 'zamek Nuki' },
          { symbol: 'camera', color: '#c3ccd4', outline: '#56636f', size: 15, text: 'kamera Tapo (klatki i dźwięk dla Alfreda)' },
          { symbol: 'camera', color: '#eeeeee', outline: '#7f1d1d', size: 15, text: 'kamera Dahua (poza mieszkaniem)' },
          { symbol: 'square', color: '#6d4c41', outline: '#fff', text: 'unifon domofonu ACO' },
          { symbol: 'circle', color: '#6d4c41', outline: '#fff', text: 'przycisk dzwonka (w HA)' }
        ] },
      { id: 'czujniki', name: 'Temperatura, zalanie, dym', color: '#c0392b',
        description: 'Czujniki Aqara w Home Assistant. Czujników czadu i gazu nie ma (kocioł stoi w piwnicy).',
        legend: [
          { symbol: 'letter', letter: 'T', color: '#fff', outline: '#c0392b', text: 'temperatura i wilgotność (Aqara)' },
          { symbol: 'triangle', color: '#1e88e5', text: 'czujnik zalania' },
          { symbol: 'pentagon', color: '#e0e0e0', outline: '#424242', text: 'czujnik dymu (Aqara)' }
        ] },
      { id: 'interfejsy', name: 'Ekrany, głośniki i komputery', color: '#2e7d32',
        description: 'Tablet przy wejściu (kanał Alfreda), głośniki Echo, Dell Wyse oraz urządzenia poza projektem Alfreda: wyświetlacze e-ink (pogoda i kalendarz) i matryca Ulanzi (status Alfreda z MQTT, DESIGN.md pkt 3.3.K).',
        legend: [
          { symbol: 'square', color: '#2e7d32', text: 'tablet przy wejściu' },
          { symbol: 'square', color: '#4a4a4a', outline: '#fff', text: 'wyświetlacz e-ink (pogoda i kalendarz, poza Alfredem)' },
          { symbol: 'square', color: '#ffb703', text: 'Ulanzi TC001 (status Alfreda z MQTT)' },
          { symbol: 'square', color: '#34495e', outline: '#fff', text: 'Dell Wyse J4105' },
          { symbol: 'circle', color: '#3cc1e6', text: 'Amazon Echo (co najwyżej głośnik)' }
        ] },
      { id: 'multimedia', name: 'Kino domowe', color: '#6a4c93',
        description: 'Szafka RTV z amplitunerem Denon, projektor na windzie sufitowej i ekran.',
        legend: [
          { symbol: 'square', color: '#6a4c93', outline: '#fff', text: 'szafka RTV (kino domowe)' },
          { symbol: 'diamond', color: '#6a4c93', text: 'projektor na windzie sufitowej' },
          { pattern: 'line', color: '#6a4c93', dash: '6 3', sw: 3, text: 'ekran projekcyjny' }
        ] },
      { id: 'oswietlenie', name: 'Oświetlenie', color: '#e0a100',
        description: 'Sufit podwieszany z płyt g-k w całym mieszkaniu: oczka fi60, lampy wiszące i kinkiety Philips Hue. Położenie punktów orientacyjne (ze szkicu Przemka). Sterowanie: Kincony T16M ze sterownikiem PLC (schowek), kinkiety przez Hue.',
        legend: [
          { symbol: 'downlight', size: 8, text: 'oczko fi60 wpuszczane w sufit' },
          { symbol: 'pendant', size: 11, text: 'lampa wisząca' },
          { symbol: 'sconce', color: '#ffd60a', outline: '#9a7d00', size: 11, text: 'kinkiet Philips Hue RGB' }
        ] },
      { id: 'ogrzewanie', name: 'Ogrzewanie i klimatyzacja', color: '#e4572e',
        description: 'Osiem pętli podłogówki: A–E tradycyjne (rury w jastrychu, ok. 7 cm pod posadzką), F–H frezowane (wylewka samopoziomująca, ok. 2 cm pod posadzką). Grzejnik w łazience z grzałką na gniazdku Aqara, klimatyzator AUX. Kocioł Viessmann i rozdzielacz są w kotłowni w piwnicy. Kocioł pracuje w trybie pogodowym; ogrzewanie, CWU i grzałka działają niezależnie od Alfreda, który tylko włącza i wyłącza tryb HOLIDAY w Home Assistant.',
        legend: [
          { pattern: 'area', color: '#e4572e', dash: '6 3', text: 'pętla tradycyjna (~7 cm pod posadzką)' },
          { pattern: 'area', color: '#7b2cbf', dash: '2 2', text: 'pętla frezowana (~2 cm pod posadzką)' },
          { pattern: 'rect', color: '#f7c6dc', outline: '#d63384', text: 'grzejnik łazienkowy (CO + grzałka)' },
          { symbol: 'square', color: '#fff', outline: '#d63384', text: 'gniazdko Aqara (grzałka grzejnika)' },
          { pattern: 'rect', color: '#eef4f9', outline: '#5b7c99', dash: '3 2', text: 'klimatyzator AUX (pod sufitem)' }
        ] },
      { id: 'instalacje', name: 'Instalacje i sieć', color: '#546e7a',
        description: 'Szafa sterownicza w schowku, Brix, pralka i zmywarka, klimatyzator i gniazdko grzałki. Piwnica (poza planem): kocioł Viessmann, CWU, rozdzielacz podłogówki, Kincony KC868-A16v3, gazomierz (w HA), wodomierz (jeszcze nie w HA).',
        legend: [
          { symbol: 'rack', color: '#546e7a', text: 'szafa sterownicza i teletechniczna' },
          { symbol: 'square', color: '#78909c', outline: '#fff', text: 'komputer (Brix)' },
          { pattern: 'rect', color: '#fafafa', outline: '#78909c', text: 'pralka, zmywarka' }
        ] },
      { id: 'mmwave', name: 'Czujniki mmWave (propozycja)', color: MMW_RANGE,
        description: 'Siedem czujników M1–M7 pokrywających całe mieszkanie; propozycja modeli w docs/czujniki-mmwave.md.',
        legend: [
          { symbol: 'circle', color: MMW, outline: '#fff', status: 'proposed', text: 'czujnik mmWave' },
          { pattern: 'range', color: MMW_RANGE, text: 'zasięg w swoim pomieszczeniu' },
          { pattern: 'hatch', color: MMW_RANGE, text: 'wiązka w sąsiednim pomieszczeniu (do zamaskowania)' },
          { pattern: 'line', color: '#d62828', dash: '4 3', text: 'strefa wykluczona (żaluzje klimatyzatora)' }
        ] },
      { id: 'audio', name: 'Audio Alfreda (propozycja)', color: NODE,
        description: 'Węzły A1–A6 z ciągłym nasłuchem w salonie, biurze i sypialni oraz mikrofony kamer: A7 (Reolink, pomocniczo) i A8 (Tapo, pokój Romka); uzasadnienie w docs/mikrofony.md.',
        legend: [
          { symbol: 'circle', color: NODE, outline: '#fff', text: 'mikrofon konferencyjny Jabra Speak2 40' },
          { symbol: 'hexagon', color: NODE, outline: '#fff', text: 'ReSpeaker XVF3800 z sygnałem z Denona' },
          { symbol: 'diamond', color: NODE, outline: '#fff', text: 'satelita Home Assistant Voice' },
          { symbol: 'square', color: NODE, outline: '#fff', text: 'tablet przy wejściu (A1)' },
          { symbol: 'camera', color: NODE, outline: '#0b3a8f', size: 15, text: 'mikrofon kamery (A7, A8)' },
          { pattern: 'range', color: NODE, text: 'zasięg węzła (orientacyjnie)' },
          { pattern: 'crosshatch', color: '#8a8a8a', text: 'bez mikrofonów (łazienka)' },
          { pattern: 'line', color: '#555555', dash: '3 3', text: 'odległość od środka stołu' }
        ] },
      { id: 'prywatnosc', name: 'Prywatność i strefy', color: '#8e44ad',
        description: 'Łazienka bez mikrofonów, cisza podczas wideorozmowy przy biurku i uwagi o prywatności.',
        legend: [
          { pattern: 'crosshatch', color: '#8a8a8a', text: 'bez mikrofonów (łazienka)' },
          { pattern: 'hatch', color: '#8e44ad', text: 'cisza podczas wideorozmowy przy biurku' },
          { pattern: 'text', color: PRIVACY, text: 'uwagi o prywatności' }
        ] },
      { id: 'hps', name: 'Obszary HPS (Home Assistant)', color: '#3949ab',
        description: 'Podział otwartej przestrzeni salonu na obszary, które HPS podaje w Home Assistant jako pomieszczenie domownika: wejście, salon, RTV i kuchnia (aneks ze stołem). Pozostałe pomieszczenia są osobnymi wartościami. Granice orientacyjne, z histerezą ok. 0,3–0,5 m.',
        legend: [
          { pattern: 'area-plain', color: '#00897b', text: 'wejście — przy drzwiach' },
          { pattern: 'area-plain', color: '#3949ab', text: 'salon — reszta pomieszczenia' },
          { pattern: 'area-plain', color: '#8e24aa', text: 'RTV — telewizor i narożnik' },
          { pattern: 'area-plain', color: '#ef6c00', text: 'kuchnia — aneks i stół' }
        ] }
    ],

    views: [
      { id: 'stan', name: 'Stan obecny', layers: ['meble', 'opisy', 'bezpieczenstwo', 'czujniki', 'interfejsy', 'multimedia', 'instalacje'], furnitureOpacity: 0.55 },
      { id: 'umeblowanie', name: 'Umeblowanie', layers: ['meble', 'opisy'], furnitureOpacity: 1 },
      { id: 'wymiary', name: 'Wymiary', layers: ['meble', 'opisy', 'wymiary'], furnitureOpacity: 0.25 },
      { id: 'oswietlenie', name: 'Oświetlenie', layers: ['meble', 'opisy', 'oswietlenie'], furnitureOpacity: 0.45 },
      { id: 'ogrzewanie', name: 'Ogrzewanie', layers: ['meble', 'opisy', 'ogrzewanie', 'czujniki'], furnitureOpacity: 0.3 },
      { id: 'mmwave', name: 'mmWave', layers: ['meble', 'opisy', 'mmwave'], furnitureOpacity: 0.5 },
      { id: 'audio', name: 'Audio', layers: ['meble', 'opisy', 'audio'], furnitureOpacity: 0.5 },
      { id: 'prywatnosc', name: 'Prywatność', layers: ['meble', 'opisy', 'prywatnosc', 'bezpieczenstwo', 'interfejsy'], furnitureOpacity: 0.5 },
      { id: 'hps', name: 'Obszary HPS', layers: ['meble', 'opisy', 'hps'], furnitureOpacity: 0.45 },
      { id: 'wszystko', name: 'Wszystko', layers: '*', furnitureOpacity: 0.4 }
    ],
    defaultView: 'stan',

    elements: [
      // ---------------- Cameras, alarm and entrance ----------------
      { type: 'device', id: 'reolink', layers: ['bezpieczenstwo'], status: 'existing',
        name: 'Kamera Reolink 180°', model: 'Reolink Duo 2V', xy: [808, 567],
        symbol: 'camera', direction: 118, color: '#d62828', outline: '#5c0a0a', size: 18,
        label: { text: 'Reolink 180° (280 cm)', dx: 67, dy: -29, color: '#9d0208' },
        range: { shape: 'sector', r_m: 9, from: 28, to: 208, clip: 'salon', color: '#ff5a5f', opacity: 0.12 },
        description: 'Pod sufitem (280 cm), w narożniku przy stole jadalnym i drzwiach balkonowych. Patrzy po przekątnej salonu na szafę przy wejściu. Mapowanie osób na plan (x, y), śledzenie trajektorii i rozpoznawanie pozy (YOLO-Pose). Płytę indukcyjną widać. Nagrania z dźwiękiem w QVR Pro na QNAP-ie; mikrofon kamery jest też pomocniczym źródłem dźwięku dla Alfreda (A7).',
        notes: 'Poza kadrem lub na jego krawędzi: wnętrza pokoi, łazienki i schowka, drzwi balkonowe i balkon oraz prawa strona stołu tuż przy kamerze.',
        links: [L('DESIGN.md — pkt 2.2', DESIGN), L('Analiza planu mieszkania', ANALYSIS)] },
      { type: 'device', id: 'pir-salon', layers: ['bezpieczenstwo'], status: 'existing',
        name: 'Czujka ruchu PIR — salon', model: 'system alarmowy (PLC)', xy: [796, 552],
        symbol: 'pir', direction: 125, color: '#f08c2e', outline: '#7a3d00', size: 13,
        label: { text: 'PIR', dx: -32, dy: -20, color: '#b05a12' },
        range: { shape: 'sector', r_m: 9, from: 67.5, to: 182.5, clip: 'salon', color: '#f4a261', opacity: 0.13 },
        description: 'Pod sufitem, obok kamery Reolink.' },
      { type: 'device', id: 'pir-dziecko', layers: ['bezpieczenstwo'], status: 'existing',
        name: 'Czujka ruchu PIR — pokój Romka', model: 'system alarmowy (PLC)', xy: [370, 424],
        symbol: 'pir', direction: 140, color: '#f08c2e', outline: '#7a3d00', size: 13,
        label: { text: 'PIR', dx: 32, dy: -14, color: '#b05a12' },
        range: { shape: 'sector', r_m: 6, from: 82.5, to: 197.5, clip: 'dziecko', color: '#f4a261', opacity: 0.13 },
        description: 'Pod sufitem, przy drzwiach.' },
      { type: 'device', id: 'pir-biuro', layers: ['bezpieczenstwo'], status: 'existing',
        name: 'Czujka ruchu PIR — biuro', model: 'system alarmowy (PLC)', xy: [381, 458],
        symbol: 'pir', direction: 253, color: '#f08c2e', outline: '#7a3d00', size: 13,
        label: { text: 'PIR', dx: -30, dy: 19, color: '#b05a12' },
        range: { shape: 'sector', r_m: 6, from: 195.5, to: 310.5, clip: 'biuro', color: '#f4a261', opacity: 0.13 },
        description: 'Pod sufitem, przy drzwiach — po stronie zawiasów, obok szafy. Szkło nie przepuszcza podczerwieni: przy zamkniętych drzwiach przesuwnych czujka nie widzi sypialni.',
        notes: 'Sypialnia nie ma własnej czujki — przewodowej nie będzie, ewentualnie bezprzewodowa.' },
      { type: 'device', id: 'kontaktron-wejscie', layers: ['bezpieczenstwo'], status: 'existing',
        name: 'Kontaktron — drzwi wejściowe', xy: [612, 263], symbol: 'square', color: '#7b2cbf', outline: '#fff', size: 7,
        description: 'Wejście alarmowe; drzwi mają też zamek Nuki.' },
      { type: 'device', id: 'kontaktron-lazienka', layers: ['bezpieczenstwo'], status: 'existing', room: 'lazienka',
        name: 'Kontaktron — drzwi łazienki', xy: [706, 315], symbol: 'square', color: '#7b2cbf', outline: '#fff', size: 7,
        description: 'Na drzwiach łazienki.' },
      { type: 'device', id: 'kontaktron-balkon', layers: ['bezpieczenstwo'], status: 'existing', room: 'salon',
        name: 'Kontaktron — drzwi balkonowe', model: 'Aqara', xy: [900, 581], symbol: 'square', color: '#7b2cbf', outline: '#fff', size: 7,
        description: 'Na drzwiach balkonowych.' },
      { type: 'device', id: 'nuki', layers: ['bezpieczenstwo'], status: 'existing',
        name: 'Zamek Nuki', model: 'odcisk palca / klawiatura', xy: [598, 273], symbol: 'square', color: '#37474f', outline: '#fff', size: 7,
        description: 'Zamek drzwi wejściowych. Alfred nigdy go nie otwiera ani nie odryglowuje — twarda blokada (pkt 1.4).',
        links: [L('DESIGN.md — pkt 1.4', DESIGN)] },
      { type: 'device', id: 'tapo', layers: ['bezpieczenstwo', 'prywatnosc'], status: 'existing',
        name: 'Kamera TP-Link Tapo', xy: [128, 420], symbol: 'camera', direction: 36, color: '#c3ccd4', outline: '#56636f', size: 14,
        label: { text: 'Tapo (klatki i dźwięk)', dx: 55, dy: -26, color: '#56636f' },
        description: 'Na blacie biurka, w rogu pokoju od strony sypialni. Odizolowana sieciowo (VLAN). Nagrania z dźwiękiem w QVR Pro na QNAP-ie (kopia na Newtonie). Alfred bierze z niej pojedyncze klatki do identyfikacji osób (etap 1) oraz dźwięk do poleceń i transkrypcji (A8).' },
      { type: 'device', id: 'dahua', layers: ['bezpieczenstwo'], status: 'existing', approximate: true,
        name: 'Kamera Dahua — korytarz kamienicy', xy: [585, 190], symbol: 'camera', direction: -57, color: '#eeeeee', outline: '#7f1d1d', size: 15,
        label: { text: 'Dahua (korytarz)', dx: -50, dy: -6, color: '#7f1d1d' },
        description: 'Poza mieszkaniem, na suficie korytarza kamienicy, bez mikrofonu. Patrzy na drzwi wejściowe pod kątem ok. 30° od ich osi i rozpoznaje twarze osób przychodzących i wychodzących. Sąsiedzi pod drzwiami są Obcymi — bez tożsamości, chyba że są zarejestrowanymi gośćmi.',
        notes: 'Na planie położenie umowne. Nagrania: propozycja — tylko zdarzenia przy naszych drzwiach, z maską prywatności na resztę korytarza.',
        links: [L('DESIGN.md — pkt 1.6 i 2.2', DESIGN), L('DESIGN-domofon.md', INTERCOM)] },
      { type: 'device', id: 'unifon', layers: ['bezpieczenstwo'], status: 'existing',
        name: 'Unifon domofonu', model: 'ACO INS-UP720B', xy: [575, 286], symbol: 'square', color: '#6d4c41', outline: '#fff', size: 7,
        label: { text: 'unifon ACO', dx: -50, dy: 16, color: '#5d4037' },
        description: 'Przy drzwiach wejściowych, po lewej patrząc od wewnątrz. Dzwoni tylko przy wywołaniu z kasety przy wejściu do budynku.',
        notes: 'Docelowo moduł ESPHome: wykrywanie wywołania i otwieranie drzwi klatki przez domownika w aplikacji HA — nigdy przez Alfreda.',
        links: [L('DESIGN-domofon.md', INTERCOM)] },
      { type: 'device', id: 'dzwonek', layers: ['bezpieczenstwo'], status: 'existing',
        name: 'Przycisk dzwonka przy drzwiach', xy: [566, 229], symbol: 'circle', color: '#6d4c41', outline: '#fff', size: 7,
        label: { text: 'przycisk dzwonka (w HA)', dx: -52, dy: -16, color: '#5d4037' },
        description: 'Od strony korytarza, po prawej stronie drzwi (stojąc na zewnątrz). Jest w Home Assistant, ale dziś nic nie uruchamia — decyzja o działaniu odłożona.',
        links: [L('DESIGN-domofon.md', INTERCOM)] },
      { type: 'note', id: 'nota-szklo', layers: ['bezpieczenstwo', 'prywatnosc'], name: 'Szklana ścianka loftowa',
        xy: [270, 500], dx: 62, dy: -6, text: 'szkło blokuje podczerwień', color: '#6d4c41',
        description: 'Szklana ścianka z podwójnymi drzwiami przesuwnymi: czujka PIR w biurze nie widzi sypialni, a czujniki mmWave widzą przez szkło, więc trzeba wykluczyć strefy.' },

      // ---------------- Sensors ----------------
      { type: 'device', id: 'temp-salon', layers: ['czujniki'], status: 'existing',
        name: 'Temperatura i wilgotność — salon', model: 'Aqara', xy: [560, 585],
        symbol: 'letter', letter: 'T', color: '#fff', outline: '#c0392b', size: 10,
        description: 'Na małym okrągłym stoliku między szafką RTV a narożnikiem.' },
      { type: 'device', id: 'temp-dziecko', layers: ['czujniki'], status: 'existing',
        name: 'Temperatura i wilgotność — pokój Romka', model: 'Aqara', xy: [345, 341],
        symbol: 'letter', letter: 'T', color: '#fff', outline: '#c0392b', size: 10,
        description: 'Na boku szafy od strony drzwi.' },
      { type: 'device', id: 'temp-sypialnia', layers: ['czujniki'], status: 'existing',
        name: 'Temperatura i wilgotność — sypialnia', model: 'Aqara', xy: [180, 445],
        symbol: 'letter', letter: 'T', color: '#fff', outline: '#c0392b', size: 10,
        description: 'Na komodzie (osobny od biura).' },
      { type: 'device', id: 'temp-biuro', layers: ['czujniki'], status: 'existing',
        name: 'Temperatura i wilgotność — biuro', model: 'Aqara', xy: [342, 611],
        symbol: 'letter', letter: 'T', color: '#fff', outline: '#c0392b', size: 10,
        description: 'Na środku biurka (osobny od sypialni).' },
      { type: 'device', id: 'temp-lazienka', layers: ['czujniki'], status: 'existing', approximate: true,
        name: 'Temperatura i wilgotność — łazienka', model: 'Aqara', xy: [850, 228],
        symbol: 'letter', letter: 'T', color: '#fff', outline: '#c0392b', size: 10,
        description: 'Położenie do uzupełnienia.' },
      { type: 'device', id: 'temp-schowek', layers: ['czujniki'], status: 'existing', approximate: true,
        name: 'Temperatura i wilgotność — schowek', model: 'Aqara', xy: [508, 336],
        symbol: 'letter', letter: 'T', color: '#fff', outline: '#c0392b', size: 10,
        description: 'Położenie do uzupełnienia.' },
      { type: 'device', id: 'zalanie-zmywarka', layers: ['czujniki'], status: 'existing', approximate: true,
        name: 'Czujnik zalania — pod zmywarką', model: 'Aqara', xy: [922, 425], symbol: 'triangle', color: '#1e88e5', size: 9,
        label: { text: 'zalanie (zmywarka)', dx: -76, dy: -12, color: '#1565c0' },
        description: 'Pilny alarm (F1): komunikat we wszystkich pomieszczeniach, powiadomienia krytyczne na iPhonach i miganie lamp — w każdym trybie.',
        notes: 'Położenie zmywarki orientacyjne.' },
      { type: 'device', id: 'zalanie-pralka', layers: ['czujniki'], status: 'existing',
        name: 'Czujnik zalania — pod pralką', model: 'Aqara', xy: [415, 334], symbol: 'triangle', color: '#1e88e5', size: 9,
        label: { text: 'zalanie (pralka)', dx: -46, dy: -61, color: '#1565c0' },
        description: 'Pod pralką w lewym rogu schowka. Pilny alarm (F1), jak pod zmywarką.' },
      { type: 'device', id: 'dym', layers: ['czujniki'], status: 'existing',
        name: 'Czujnik dymu', model: 'Aqara', xy: [788, 612], symbol: 'pentagon', color: '#e0e0e0', outline: '#424242', size: 10,
        label: { text: 'czujnik dymu', dx: -12, dy: 87, color: '#424242' },
        description: 'Obok klimatyzatora. Pilny alarm (F1) — Alfred nie może go wyciszyć ani wyłączyć.',
        notes: 'Czujników czadu i gazu nie ma (kocioł gazowy stoi w piwnicy; może później).' },

      // ---------------- Screens, speakers and computers ----------------
      { type: 'device', id: 'tablet', layers: ['interfejsy'], status: 'planned',
        name: 'Tablet Xiaomi Pad 7', model: 'Fully Kiosk Browser + HA Assist Satellite', xy: [575, 271],
        symbol: 'square', color: '#2e7d32', size: 10,
        label: { text: 'tablet', dx: -52, dy: -17, color: '#1b5e20' },
        description: 'Na ścianie przy drzwiach wejściowych, między drzwiami a szafą. Panel sterowania domem i przednia kamera z rozpoznawaniem twarzy; węzeł audio A1.',
        notes: 'Widok osobisty tylko dla rozpoznanego domownika, gdy nikt nie stoi za nim.',
        links: [L('DESIGN.md — pkt 1.2 (pkt 5) i 2.2', DESIGN)] },
      { type: 'device', id: 'e1001', layers: ['interfejsy'], status: 'existing',
        name: 'Wyświetlacz e-ink E1001', xy: [672, 268], symbol: 'square', color: '#4a4a4a', outline: '#fff', size: 7,
        label: { text: 'E1001 (półka)', dx: 15, dy: 36, color: '#333333' },
        description: 'Na półce ściennej przy drzwiach wejściowych, po prawej stronie patrząc od mieszkania. Pogoda i agenda z kalendarza Google, odświeżanie co 15 minut (Larapaper na Dell Wyse). Nie należy do projektu Alfreda — wydarzenia dodane przez Alfreda do kalendarza pojawią się tu same.' },
      { type: 'device', id: 'e1002', layers: ['interfejsy'], status: 'existing',
        name: 'Wyświetlacz e-ink E1002', xy: [430, 616], symbol: 'square', color: '#4a4a4a', outline: '#fff', size: 7,
        label: { text: 'E1002', dx: -4, dy: 87, color: '#333333' },
        description: 'Na półce przy biurku, obok Dell Wyse. Pogoda i agenda z kalendarza Google, odświeżanie co 15 minut. Nie należy do projektu Alfreda.' },
      { type: 'device', id: 'ulanzi', layers: ['interfejsy'], status: 'existing',
        name: 'Matryca LED Ulanzi TC001', xy: [490, 630], symbol: 'square', color: '#ffb703', size: 8,
        label: { text: 'Ulanzi', dx: -38, dy: 6, color: '#9a6b00' },
        description: 'Na szafce RTV. Pokazuje status Alfreda — wykrywanie mowy, tryb prywatny, tryb mieszkania, mówiący Alfred — z webhooków lub MQTT (DESIGN.md pkt 3.3.K). Sama matryca nie należy do projektu Alfreda; status nie zawiera imion ani treści.',
        links: [L('DESIGN.md — pkt 3.3.K', DESIGN)] },
      { type: 'device', id: 'wyse', layers: ['interfejsy'], status: 'existing',
        name: 'Dell Wyse J4105', xy: [430, 636], symbol: 'square', color: '#34495e', outline: '#fff', size: 7,
        label: { text: 'Dell Wyse (półka przy biurku)', dx: 84, dy: 84, color: '#34495e' },
        description: 'Na półce przy biurku. Obsługa e-papieru (Larapaper, poza projektem Alfreda); planowany host węzła audio biura A3 z mikrofonem na biurku.' },
      { type: 'device', id: 'echo-rtv', layers: ['interfejsy', 'audio'], status: 'existing',
        name: 'Amazon Echo — szafka RTV', xy: [490, 518], symbol: 'circle', color: '#3cc1e6', size: 9,
        label: { text: 'Echo', dx: -24, dy: -12, color: '#1d7fa3' },
        description: 'Dla Alfreda co najwyżej głośnik — bez dostępu do mikrofonu.' },
      { type: 'device', id: 'echo-sypialnia', layers: ['interfejsy', 'audio'], status: 'existing',
        name: 'Amazon Echo — zagłówek łóżka', xy: [150, 638], symbol: 'circle', color: '#3cc1e6', size: 9,
        label: { text: 'Echo', dx: -6, dy: -36, color: '#1d7fa3' },
        description: 'Na półeczce w zagłówku łóżka. Dla Alfreda co najwyżej głośnik.' },

      // ---------------- Home cinema ----------------
      { type: 'device', id: 'rtv', layers: ['multimedia'], status: 'existing',
        name: 'Kino domowe — szafka RTV', model: 'Denon AVR-X2800H, kolumny Polk Audio, TV, Octagon SF8008, PS5', xy: [490, 592],
        symbol: 'square', color: '#6a4c93', outline: '#fff', size: 8,
        label: { text: 'kino domowe', dx: 40, dy: 32, color: '#4a3470' },
        description: 'Z kanału centralnego Denona, przez konwerter z izolacją transformatorową, idzie sygnał wzorcowy do węzła audio A5 — węzeł odejmuje dźwięk telewizora od mikrofonu.',
        links: [L('Mikrofony i głośniki Alfreda', MICROPHONES)] },
      { type: 'device', id: 'projektor', layers: ['multimedia'], status: 'existing', approximate: true,
        name: 'Projektor na windzie sufitowej', xy: [625, 598], symbol: 'diamond', color: '#6a4c93', size: 9,
        label: { text: 'projektor', dx: 0, dy: 14, color: '#4a3470' },
        description: 'Winda projektora i ekran są sterowane z szafy w schowku. Twarda blokada: winda nie rusza, gdy projektor jest włączony albo stygnie.',
        notes: 'Położenie na planie orientacyjne.' },
      { type: 'device', id: 'ekran', layers: ['multimedia'], status: 'existing', approximate: true,
        name: 'Ekran projekcyjny', xy: [505, 573],
        drawing: [{ p: 'line', x1: 505, y1: 518, x2: 505, y2: 628, stroke: '#6a4c93', sw: 3, dash: '6 3' }],
        description: 'Opuszczany przed ścianą RTV; sterowany z szafy w schowku.',
        notes: 'Położenie na planie orientacyjne.' },

      // ---------------- Lighting, heating and air conditioning ----------------
      { type: 'device', id: 'klimatyzator', layers: ['ogrzewanie', 'instalacje'], status: 'existing',
        name: 'Klimatyzator AUX', model: 'jednostka wewnętrzna', xy: [805, 604],
        drawing: [
          { p: 'rect', x1: 799, y1: 582, x2: 811, y2: 626, fill: '#eef4f9', stroke: '#5b7c99', sw: 1.1, dash: '3 2' },
          { p: 'arrow', x1: 797, y1: 604, x2: 768, y2: 604, stroke: '#8fb3cf', sw: 1.3 }
        ],
        label: { text: 'klimatyzator', dx: -22, dy: 30, color: '#5b7c99' },
        description: 'Pod sufitem, na środku ściany pod kamerą Reolink, nad narożnikiem stołu. Sterowanie przez Home Assistant w dozwolonych zakresach (pkt 1.4).',
        notes: 'Ruchome żaluzje: w czujnikach mmWave do wykluczenia strefą.' },
      { type: 'device', id: 'hue-1', layers: ['oswietlenie'], status: 'existing',
        name: 'Kinkiet Philips Hue RGB — lewe stanowisko', xy: [305, 643], symbol: 'sconce', direction: 90, color: '#ffd60a', outline: '#9a7d00', size: 12,
        label: { text: 'kinkiety Hue', dx: 36, dy: 22, color: '#7a6400' },
        description: 'Na ścianie nad biurkiem. Podczas wideorozmowy Alfred potwierdza polecenia mignięciem światła (pkt 1.10).' },
      { type: 'device', id: 'hue-2', layers: ['oswietlenie'], status: 'existing',
        name: 'Kinkiet Philips Hue RGB — prawe stanowisko', xy: [378, 643], symbol: 'sconce', direction: 90, color: '#ffd60a', outline: '#9a7d00', size: 12,
        description: 'Na ścianie nad biurkiem.' },
      { type: 'device', id: 'grzejnik-lazienka', layers: ['ogrzewanie'], status: 'existing',
        name: 'Grzejnik łazienkowy', model: 'obieg CO + grzałka elektryczna', xy: [838, 295],
        drawing: [{ p: 'rect', x1: 823.6, y1: 293, x2: 852.1, y2: 297, fill: '#f7c6dc', stroke: '#d63384', sw: 1 }],
        description: 'Podłączony do centralnego ogrzewania (kocioł Viessmann w piwnicy); ma też grzałkę elektryczną włączaną gniazdkiem Aqara — dogrzewanie łazienki i suszenie ręczników poza sezonem grzewczym. Sterowanie z Home Assistant, poza Alfredem.',
        links: [L('DESIGN.md — pkt 2.2 i 2.3', DESIGN)] },
      { type: 'device', id: 'gniazdko-grzejnik', layers: ['ogrzewanie', 'instalacje'], status: 'existing', approximate: true,
        name: 'Gniazdko Aqara — grzałka grzejnika', model: 'Aqara (Home Assistant)', xy: [860, 291],
        symbol: 'square', color: '#fff', outline: '#d63384', size: 7,
        label: { text: 'gniazdko Aqara', dx: 40, dy: 34, color: '#a4245f' },
        description: 'Włącza grzałkę elektryczną grzejnika w łazience. Sterowanie z Home Assistant — poza Alfredem.',
        notes: 'Położenie gniazdka orientacyjne.',
        links: [L('DESIGN.md — pkt 2.2', DESIGN)] },

      // ---------------- Installations and network ----------------
      { type: 'device', id: 'szafa-sterownicza', layers: ['instalacje'], status: 'existing', approximate: true,
        name: 'Szafa sterownicza i teletechniczna', model: 'QNAP TS-453D · PLC · Kincony T16M · router · switche',
        xy: [455, 316], symbol: 'rack', color: '#546e7a', size: 12,
        label: { text: 'QNAP · PLC · Kincony\nrouter · switche', dx: 0, dy: 24, color: '#455a64', size: 6.4 },
        description: 'QNAP TS-453D (Home Assistant z MCP, Jellyfin, rejestrator QVR Pro — nagrania kamer z dźwiękiem), sterownik PLC alarmu (Modbus RTU/TCP), Kincony T16M (oświetlenie), sterowanie windą projektora i ekranem, router (1 Gb/s / 300 Mb/s), switche zarządzalne, rozdzielnia sieciowa z patchpanelem, główna rozdzielnia elektryczna z pomiarem energii na 3 fazach, Access Point Wi-Fi. QNAP i sieć na UPS.',
        notes: 'Układ urządzeń w schowku orientacyjny.',
        links: [L('DESIGN.md — pkt 2.2', DESIGN)] },
      { type: 'device', id: 'brix', layers: ['instalacje'], status: 'existing', approximate: true,
        name: 'Gigabyte Brix J3160', xy: [480, 300], symbol: 'square', color: '#78909c', outline: '#fff', size: 7,
        description: 'Dziś bez roli (2 porty USB, cichy).',
        notes: 'Propozycja: host węzła audio A5 przy szafce RTV.' },
      { type: 'device', id: 'pralka', layers: ['instalacje'], status: 'existing',
        name: 'Pralka', xy: [415, 334],
        drawing: [
          { p: 'rect', x1: 399, y1: 317, x2: 431, y2: 351, rx: 2, fill: '#fafafa', stroke: '#78909c', sw: 1 },
          { p: 'circle', cx: 415, cy: 334, r: 10, fill: 'none', stroke: '#90a4ae', sw: 1 }
        ],
        description: 'W lewym rogu schowka, tuż za drzwiami; pod nią czujnik zalania.' },
      { type: 'device', id: 'zmywarka', layers: ['instalacje'], status: 'existing', approximate: true,
        name: 'Zmywarka', xy: [921, 425],
        drawing: [{ p: 'group', cx: 921, cy: 425, rot: -7.3, items: [
          { p: 'rect', x1: 908, y1: 412, x2: 934, y2: 438, rx: 2, fill: '#fafafa', stroke: '#78909c', sw: 1 },
          { p: 'line', x1: 910, y1: 417, x2: 932, y2: 417, stroke: '#90a4ae', sw: 0.8 }
        ] }],
        description: 'W zabudowie kuchennej; pod nią czujnik zalania.' },

      // ---------------- mmWave sensors (proposal) ----------------
      { type: 'device', id: 'M1', layers: ['mmwave'], status: 'proposed',
        name: 'M1 — mmWave, sypialnia', model: 'Everything Presence Pro', xy: [182, 640],
        symbol: 'circle', color: MMW, outline: '#fff', size: 13,
        label: { text: 'M1', dx: 0, dy: 19, color: '#0b3d36', bold: true, frame: true, size: 9 },
        range: { shape: 'sector', r_m: 4.0, from: 30, to: 150, clip: 'sypialnia', color: MMW_RANGE, opacity: 0.24, spill: ['biuro', 'dziecko'] },
        description: 'Ściana zewnętrzna nad wezgłowiem łóżka, ok. 1,6–1,8 m; skierowany w stronę ściany z pokojem dziecka, lekko w dół. Obejmuje łóżko (każdą stronę osobno) i resztę sypialni.',
        notes: 'Przez szkło widzi biuro, a na końcu zasięgu skraj pokoju dziecka — te obszary trzeba wykluczyć strefami.',
        links: [L('Czujniki mmWave', MMWAVE)] },
      { type: 'device', id: 'M2', layers: ['mmwave'], status: 'proposed',
        name: 'M2 — mmWave, biuro', model: 'Everything Presence Pro', xy: [444, 640],
        symbol: 'circle', color: MMW, outline: '#fff', size: 13,
        label: { text: 'M2', dx: 0, dy: 19, color: '#0b3d36', bold: true, frame: true, size: 9 },
        range: { shape: 'sector', r_m: 4.5, from: 75, to: 195, clip: 'biuro', color: MMW_RANGE, opacity: 0.24, spill: ['sypialnia', 'dziecko'] },
        description: 'Narożnik przy regale 70×50, ok. 2,0 m; po przekątnej, w stronę drzwi do biura. Obejmuje oba stanowiska przy biurku (każde osobno), drzwi do biura i drzwi przesuwne.',
        notes: 'Przez szkło widzi sypialnię, a przez ścianę z dziurawki część pokoju dziecka — do wykluczenia.',
        links: [L('Czujniki mmWave', MMWAVE)] },
      { type: 'device', id: 'M3', layers: ['mmwave'], status: 'proposed',
        name: 'M3 — mmWave, pokój Romka', model: 'Everything Presence Pro', xy: [356, 427],
        symbol: 'circle', color: MMW, outline: '#fff', size: 13,
        label: { text: 'M3', dx: 19, dy: -7, color: '#0b3d36', bold: true, frame: true, size: 9 },
        range: { shape: 'sector', r_m: 5.3, from: 68, to: 188, clip: 'dziecko', color: MMW_RANGE, opacity: 0.24, spill: ['sypialnia', 'biuro', 'schowek'] },
        description: 'Narożnik przy drzwiach, na ścianie z dziurawki, co najmniej 1,8 m (poza zasięgiem dziecka); po przekątnej, w stronę łóżka i okna. Obejmuje łóżko, biureczko i podłogę.',
        notes: 'Skraj wiązki wchodzi do sypialni lub biura oraz do schowka — do wykluczenia; kabel schowany w listwie.',
        links: [L('Czujniki mmWave', MMWAVE)] },
      { type: 'device', id: 'M4', layers: ['mmwave'], status: 'proposed', room: 'lazienka',
        name: 'M4 — czujnik obecności, łazienka', model: 'Apollo MSR-2', xy: [762, 344],
        symbol: 'circle', color: MMW, outline: '#fff', size: 13,
        label: { text: 'M4', dx: 0, dy: -19, color: '#0b3d36', bold: true, frame: true, size: 9 },
        range: { shape: 'sector', r_m: 3.6, from: 20, to: 140, clip: 'lazienka', color: MMW_RANGE, opacity: 0.24, spill: ['salon'] },
        description: 'Ściana g-k od strony salonu, od wewnątrz łazienki, nad umywalką, ok. 2,0–2,2 m; w stronę ścian zewnętrznych. Prysznic walk-in jest ok. 2 m dalej, więc czujnik jest poza strefami mokrymi. Do systemu trafia tylko „zajęta / wolna”.',
        notes: 'Skraj wiązki obejmuje przedpokój przy drzwiach łazienki — do wykluczenia; montaż z dala od wody.',
        links: [L('Czujniki mmWave', MMWAVE)] },
      { type: 'device', id: 'M5', layers: ['mmwave'], status: 'proposed',
        name: 'M5 — mmWave, strefa RTV', model: 'Everything Presence Pro', xy: [483, 548],
        symbol: 'circle', color: MMW, outline: '#fff', size: 13,
        label: { text: 'M5', dx: -23, dy: 0, color: '#0b3d36', bold: true, frame: true, size: 9 },
        range: { shape: 'sector', r_m: 6.0, from: -60, to: 60, clip: 'salon', color: MMW_RANGE, opacity: 0.24 },
        description: 'Ściana RTV nad telewizorem, ok. 2,0–2,2 m; w stronę narożnika i stołu. Obejmuje narożnik (także osobę leżącą, którą oparcie zasłania przed kamerą), środek salonu i lewą stronę stołu.',
        links: [L('Czujniki mmWave', MMWAVE)] },
      { type: 'device', id: 'M6', layers: ['mmwave'], status: 'proposed',
        name: 'M6 — mmWave, aneks i jadalnia', model: 'Everything Presence Pro', xy: [921, 323],
        symbol: 'circle', color: MMW, outline: '#fff', size: 13,
        label: { text: 'M6', dx: 22, dy: -7, color: '#0b3d36', bold: true, frame: true, size: 9 },
        range: { shape: 'sector', r_m: 6.0, from: 165, to: 285, clip: 'salon', color: MMW_RANGE, opacity: 0.24, spill: ['lazienka', 'balkon'] },
        description: 'Narożnik nad początkiem zabudowy kuchennej, obok lodówki, ok. 2,3–2,4 m; w stronę stołu i drzwi balkonowych, w dół. Obejmuje zlew, płytę, stół, drzwi balkonowe i przedpokój przy łazience.',
        notes: 'Skraj wiązki sięga dolnej części łazienki — do wykluczenia; przez szybę drzwi balkonowych może wykrywać osoby na balkonie (do sprawdzenia).',
        links: [L('Czujniki mmWave', MMWAVE)] },
      { type: 'device', id: 'M7', layers: ['mmwave'], status: 'proposed',
        name: 'M7 — mmWave, korytarz', model: 'Everything Presence Pro', xy: [530, 366],
        symbol: 'circle', color: MMW, outline: '#fff', size: 13,
        label: { text: 'M7', dx: -44, dy: 17, color: '#0b3d36', bold: true, frame: true, size: 9 },
        range: { shape: 'sector', r_m: 4.0, from: 140, to: 260, clip: 'salon', color: MMW_RANGE, opacity: 0.24, spill: ['dziecko', 'biuro', 'schowek'] },
        description: 'Przy końcu szafy przy wejściu, w rogu przy schowku, ok. 2,0 m; w stronę drzwi do pokoju dziecka, biura i schowka. Obejmuje przejścia do pokoi prywatnych.',
        notes: 'Wiązka wchodzi do schowka, pokoju dziecka i biura — do wykluczenia; przydaje się głównie wtedy, gdy kamery są wyłączone.',
        links: [L('Czujniki mmWave', MMWAVE)] },
      { type: 'note', id: 'nota-klimatyzator', layers: ['mmwave'], name: 'Strefa wykluczona — klimatyzator',
        xy: [805, 604], circle_m: 0.55, dx: -70, dy: 44, text: 'klimatyzator: wykluczyć strefą', color: '#b02a2a',
        description: 'Ruchome żaluzje klimatyzatora wyglądają dla radaru jak ruch — ten obszar trzeba wykluczyć w czujnikach M5 i M6.' },

      // ---------------- Audio nodes (proposal) ----------------
      { type: 'device', id: 'A1', layers: ['audio'], status: 'planned',
        name: 'A1 — węzeł audio przy wejściu', model: 'tablet Xiaomi Pad 7', xy: [575, 271],
        symbol: 'square', color: NODE, outline: '#fff', size: 11,
        label: { text: 'A1', dx: 0, dy: 24, color: NODE, bold: true, frame: true, size: 9 },
        range: { shape: 'circle', r_m: 3.0, clip: 'salon', color: NODE, opacity: 0.14, outline: true },
        description: '4 mikrofony i głośniki tabletu; wykrywanie mowy i słowa „Alfred” na Newtonie.',
        links: [L('Mikrofony i głośniki Alfreda', MICROPHONES)] },
      { type: 'device', id: 'A2', layers: ['audio'], status: 'proposed',
        name: 'A2 — stół jadalny', model: 'Jabra Speak2 40 + Raspberry Pi Zero 2 W', xy: [771, 560],
        symbol: 'circle', color: NODE, outline: '#fff', size: 12,
        label: { text: 'A2', dx: 0, dy: -24, color: NODE, bold: true, frame: true, size: 9 },
        range: { shape: 'circle', r_m: 2.3, clip: 'salon', color: NODE, opacity: 0.14, outline: true },
        description: 'Mikrofon konferencyjny na stole, Raspberry Pi pod blatem; ciągły nasłuch. Zasięg do 2,3 m (dane producenta) — płyta, zlew i strefa RTV są dalej (linie odległości).',
        links: [L('Mikrofony i głośniki Alfreda', MICROPHONES)] },
      { type: 'device', id: 'A3', layers: ['audio'], status: 'proposed',
        name: 'A3 — biuro', model: 'Jabra Speak2 40 + Dell Wyse', xy: [342, 612],
        symbol: 'circle', color: NODE, outline: '#fff', size: 12,
        label: { text: 'A3', dx: 0, dy: -24, color: NODE, bold: true, frame: true, size: 9 },
        range: { shape: 'circle', r_m: 2.3, clip: 'biuro', color: NODE, opacity: 0.14, outline: true },
        description: 'Na biurku między stanowiskami. Podczas wideorozmowy węzeł wstrzymuje wysyłanie dźwięku, a słowo „Alfred” wykrywa lokalnie Wyse.',
        links: [L('Mikrofony i głośniki Alfreda', MICROPHONES), L('DESIGN.md — pkt 1.10', DESIGN)] },
      { type: 'device', id: 'A4', layers: ['audio'], status: 'proposed',
        name: 'A4 — aneks kuchenny', model: 'Home Assistant Voice', xy: [925, 440],
        symbol: 'diamond', color: NODE, outline: '#fff', size: 9,
        label: { text: 'A4', dx: -29, dy: 0, color: NODE, bold: true, frame: true, size: 9 },
        range: { shape: 'circle', r_m: 3.0, clip: 'salon', color: NODE, opacity: 0.14, outline: true },
        description: 'Satelita na ESP32, bez komputera-hosta.',
        links: [L('Mikrofony i głośniki Alfreda', MICROPHONES)] },
      { type: 'device', id: 'A5', layers: ['audio'], status: 'proposed',
        name: 'A5 — szafka RTV', model: 'ReSpeaker XVF3800 + Brix', xy: [490, 540],
        symbol: 'hexagon', color: NODE, outline: '#fff', size: 12,
        label: { text: 'A5', dx: 29, dy: 0, color: NODE, bold: true, frame: true, size: 9 },
        range: { shape: 'circle', r_m: 4.0, clip: 'salon', color: NODE, opacity: 0.14, outline: true },
        description: 'Macierz mikrofonów z sygnałem wzorcowym z Denona — usuwa dźwięk telewizora z mikrofonu.',
        links: [L('Mikrofony i głośniki Alfreda', MICROPHONES)] },
      { type: 'device', id: 'A6', layers: ['audio'], status: 'proposed',
        name: 'A6 — sypialnia', model: 'Home Assistant Voice', xy: [215, 638],
        symbol: 'diamond', color: NODE, outline: '#fff', size: 9,
        label: { text: 'A6', dx: 0, dy: -26, color: NODE, bold: true, frame: true, size: 9 },
        range: { shape: 'circle', r_m: 3.0, clip: 'sypialnia', color: NODE, opacity: 0.14, outline: true },
        description: 'Na półeczce w zagłówku łóżka; ciągły nasłuch, fizyczny wyłącznik mikrofonu.',
        links: [L('Mikrofony i głośniki Alfreda', MICROPHONES)] },
      { type: 'zone', id: 'bez-mikrofonow', layers: ['audio', 'prywatnosc'], name: 'Bez mikrofonów',
        rooms: ['lazienka'], pattern: 'crosshatch', color: '#8a8a8a',
        labels: [{ xy: [868, 291], t: 'bez mikrofonów' }],
        description: 'Łazienka nie ma mikrofonów Alfreda; czujnik obecności podaje tylko „zajęta / wolna”.' },
      { type: 'device', id: 'A7', layers: ['audio'], status: 'planned',
        name: 'A7 — mikrofon kamery Reolink (salon)', model: 'strumień dźwięku RTSP z kamery', xy: [808, 567],
        symbol: 'camera', direction: 118, color: NODE, outline: '#0b3a8f', size: 15,
        label: { text: 'A7', dx: 22, dy: 20, color: NODE, bold: true, frame: true, size: 9 },
        range: { shape: 'circle', r_m: 4.0, clip: 'salon', color: NODE, opacity: 0.10, outline: true },
        description: 'Źródło pomocnicze: słowo „Alfred” i polecenia, przy stole i drzwiach balkonowych także transkrypcja (od etapu 3). Pasmo 8–16 kHz, opóźnienie strumienia i brak usuwania echa — jakość do sprawdzenia.',
        links: [L('Mikrofony i głośniki Alfreda', MICROPHONES), L('DESIGN.md — pkt 3.3.C', DESIGN)] },
      { type: 'device', id: 'A8', layers: ['audio'], status: 'planned',
        name: 'A8 — mikrofon kamery Tapo (pokój Romka)', model: 'strumień dźwięku RTSP z kamery', xy: [128, 420],
        symbol: 'camera', direction: 36, color: NODE, outline: '#0b3a8f', size: 14,
        label: { text: 'A8', dx: 26, dy: 4, color: NODE, bold: true, frame: true, size: 9 },
        range: { shape: 'circle', r_m: 3.5, clip: 'dziecko', color: NODE, opacity: 0.10, outline: true },
        description: 'Słowo „Alfred”, polecenia (np. „Alfred, zgaś światło”) i ciągła transkrypcja (od etapu 3). Kamera nie odtwarza głosu Alfreda — odpowiedź gra najbliższy głośnik albo zegarek.',
        links: [L('Mikrofony i głośniki Alfreda', MICROPHONES), L('DESIGN.md — pkt 3.3.C', DESIGN)] },
      { type: 'line', id: 'odl-plyta', layers: ['audio'], name: 'Odległość od stołu do płyty',
        from: [771, 560], to: [931, 489.5], text: '≈ 3,0 m', t: 0.5, dx: 0, dy: -10 },
      { type: 'line', id: 'odl-zlew', layers: ['audio'], name: 'Odległość od stołu do zlewu',
        from: [771, 560], to: [916.5, 383.5], text: '≈ 3,9 m', t: 0.4, dx: -20, dy: 0 },
      { type: 'line', id: 'odl-rtv', layers: ['audio'], name: 'Odległość od stołu do RTV',
        from: [771, 560], to: [494, 577], text: '≈ 4,8 m', t: 0.5, dx: 0, dy: -10 },

      // ---------------- Privacy ----------------
      { type: 'zone', id: 'cisza-wideo', layers: ['prywatnosc'], name: 'Cisza podczas wideorozmowy przy biurku',
        rooms: ['biuro', 'sypialnia'], pattern: 'hatch', color: '#8e44ad',
        labels: [{ xy: [352, 572], t: 'wideorozmowa: cisza', color: PRIVACY }],
        description: 'Gdy przy biurku trwa wideorozmowa, węzeł biura wstrzymuje wysyłanie dźwięku, wypowiedzi rozmawiającego nie trafiają do L1 ani L2, a Alfred nie mówi w biurze ani w sypialni za szklaną ścianką. Odpowiedzi idą na zegarek albo Signal (pkt 1.10).',
        links: [L('DESIGN.md — pkt 1.10', DESIGN)] },
      { type: 'note', id: 'nota-tablet', layers: ['prywatnosc'], name: 'Widok osobisty na tablecie',
        xy: [575, 271], dx: 96, dy: 30, text: 'widok osobisty tylko\nprzy rozpoznanej twarzy', color: PRIVACY,
        description: 'Kalendarz i prywatny układ panelu tylko wtedy, gdy kamera tabletu rozpoznaje twarz domownika, a za nim nikt nie stoi. Przy gościach — tylko dane wspólne (pkt 1.2, pkt 5).' },
      { type: 'note', id: 'nota-romek', layers: ['prywatnosc'], name: 'Sen Romka i ciche godziny',
        xy: [250, 318], dx: 0, dy: 0, text: 'drzwi zamknięte, gdy Romek śpi\n— ciche godziny (F4)', color: PRIVACY,
        description: 'Gdy Romek śpi: niższa głośność przy jego pokoju, bez dżingli, odpowiedzi na zegarek (F4).' }
    ]
  };

  // ---------------- Layers from layers.js (generated from docs/plan/layers.json) ----------------
  var LAYERS = window.PLAN_LAYERS;
  var PLAN = window.PLAN_DATA;
  if (!LAYERS) return;

  var ROOM_NAMES = { salon: 'salon z aneksem', dziecko: 'pokój Romka', lazienka: 'łazienka', sypialnia: 'sypialnia',
    biuro: 'biuro', schowek: 'schowek' };

  function centroid(list) {
    var x = 0, y = 0;
    list.forEach(function (p) { x += p[0]; y += p[1]; });
    return [x / list.length, y / list.length];
  }

  // Bathroom (furniture): WC frame with bowl, two cabinets, washbasin, walk-in shower glass, radiator
  var BATH = LAYERS.bathroom;
  var SANITARY = { fill: '#fff', stroke: '#8a8a8a', sw: 0.8 };
  function box(b, style) {
    return Object.assign({ p: 'rect', x1: b[0], y1: b[1], x2: b[2], y2: b[3] }, style || SANITARY);
  }
  PLAN.furniture.push(
    box(BATH.wc_frame),
    { p: 'text', x: (BATH.wc_frame[0] + BATH.wc_frame[2]) / 2, y: (BATH.wc_frame[1] + BATH.wc_frame[3]) / 2, t: 'stelaż WC', size: 5 },
    { p: 'ellipse', cx: BATH.wc.cx, cy: BATH.wc.cy, rx: BATH.wc.rx, ry: BATH.wc.ry, fill: '#fff', stroke: '#8a8a8a', sw: 0.8 },
    { p: 'text', x: BATH.wc.cx, y: BATH.wc.cy, t: 'WC', size: 5.6 },
    box(BATH.washbasin),
    { p: 'ellipse', cx: (BATH.washbasin[0] + BATH.washbasin[2]) / 2, cy: (BATH.washbasin[1] + BATH.washbasin[3]) / 2 + 1,
      rx: (BATH.washbasin[2] - BATH.washbasin[0] - 10) / 2, ry: (BATH.washbasin[3] - BATH.washbasin[1] - 7) / 2,
      fill: '#dfe9f3', stroke: '#a9bccd', sw: 0.6 },
    { p: 'text', x: (BATH.washbasin[0] + BATH.washbasin[2]) / 2, y: BATH.washbasin[1] - 6, t: 'umywalka', size: 5.6 },
    { p: 'line', x1: BATH.shower.glass[0][0], y1: BATH.shower.glass[0][1], x2: BATH.shower.glass[1][0],
      y2: BATH.shower.glass[1][1], stroke: C.glass, sw: 2.2 },
    { p: 'text', x: BATH.shower.label[0], y: BATH.shower.label[1], t: 'prysznic\nwalk-in', size: 6 },
    box(BATH.radiator, { fill: '#f7c6dc', stroke: '#d63384', sw: 0.9 }),
    { p: 'text', x: (BATH.radiator[0] + BATH.radiator[2]) / 2, y: BATH.radiator[1] - 6, t: 'grzejnik', size: 5.6, color: '#a4245f' }
  );
  BATH.cabinets.forEach(function (b) {
    PLAN.furniture.push(box(b), { p: 'text', x: (b[0] + b[2]) / 2, y: (b[1] + b[3]) / 2, t: 'szafka', size: 5.6 });
  });

  // Dimensions from the PDF plan
  var DIMENSION_COLOR = { wall: '#1f4fd8', opening: '#1c8a3a', user: '#b00020' };
  var DIMENSION_KIND = { wall: 'ściana', opening: 'otwór okienny lub drzwiowy', user: 'wymiar dopisany przez Przemka' };
  LAYERS.dimensions.forEach(function (d) {
    PLAN.elements.push({ type: 'dimension', id: d.id, layers: ['wymiary'], kind: d.kind, color: DIMENSION_COLOR[d.kind],
      name: 'Wymiar ' + d.text + ' cm', text: d.text, p1: d.p1, p2: d.p2, e1: d.e1, e2: d.e2, t: d.t, rot: d.rot,
      xy: [(d.p1[0] + d.p2[0]) / 2, (d.p1[1] + d.p2[1]) / 2],
      description: (d.description ? d.description + ' ' : '') + 'Z planu PDF (str. 1): ' + DIMENSION_KIND[d.kind] + '.' });
  });

  // Light points: downlights (grouped by room) and pendant lamps
  Object.keys(LAYERS.downlights).forEach(function (room) {
    var list = LAYERS.downlights[room];
    PLAN.elements.push({ type: 'points', id: 'oczka-' + room, layers: ['oswietlenie'], status: 'existing', room: room,
      name: 'Oczka fi60 — ' + ROOM_NAMES[room] + ' (' + list.length + ' szt.)', symbol: 'downlight', size: 7,
      points: list, xy: centroid(list),
      description: 'Oprawy wpuszczane w sufit podwieszany z płyt g-k. Położenie orientacyjne (ze szkicu Przemka).' });
  });
  var LAMP_PLACE = { salon: 'nad stołem jadalnym', dziecko: 'w pokoju Romka', sypialnia: 'w sypialni' };
  LAYERS.pendants.forEach(function (lamp) {
    PLAN.elements.push({ type: 'device', id: 'lampa-' + lamp.room, layers: ['oswietlenie'], status: 'existing',
      room: lamp.room, name: 'Lampa wisząca — ' + ROOM_NAMES[lamp.room], xy: lamp.xy,
      symbol: 'pendant', size: 11,
      description: 'Lampa wisząca ' + (LAMP_PLACE[lamp.room] || '') + ', z sufitu podwieszanego. Położenie orientacyjne (ze szkicu Przemka).' });
  });

  // Floor heating loops
  var LOOP = {
    traditional: { color: '#e4572e', dash: '6 3', caption: '~7 cm', name: 'tradycyjna',
      description: 'Podłogówka tradycyjna: rury w jastrychu, ok. 7 cm pod posadzką.' },
    milled: { color: '#7b2cbf', dash: '2 2', caption: '~2 cm', name: 'frezowana',
      description: 'Podłogówka frezowana: rury w rowkach wyfrezowanych w wylewce, przykryte wylewką samopoziomującą — ok. 2 cm pod posadzką. Nie wiercić w podłodze (progi, meble, listwy).' }
  };
  LAYERS.loops.forEach(function (loop) {
    var t = LOOP[loop.type];
    PLAN.elements.push({ type: 'area', id: 'petla-' + loop.id, layers: ['ogrzewanie'], status: 'existing',
      name: 'Pętla podłogówki ' + loop.id + ' (' + t.name + ')', poly: loop.poly, letter: loop.id, caption: t.caption,
      label: loop.label, xy: loop.label, color: t.color, dash: t.dash,
      description: t.description + ' Zasilanie z rozdzielacza w kotłowni w piwnicy. Przebieg i granice pętli orientacyjne (ze szkicu Przemka).' });
  });

  // HPS areas in the open space of the living room: values of a household member's room in Home Assistant (DESIGN-hps.md, section 4.1)
  var HPS_AREA = {
    wejscie: { color: '#00897b', description: 'Przy drzwiach wejściowych: przedpokój z szafą, tablet i wejście do łazienki.' },
    salon: { color: '#3949ab', description: 'Reszta otwartej przestrzeni: przejście do pokoju Romka, schowka i biura oraz środek salonu.' },
    rtv: { color: '#8e24aa', description: 'Szafka RTV z telewizorem, narożnik i stolik.' },
    kuchnia: { color: '#ef6c00', description: 'Aneks kuchenny (lodówka, zlew, płyta) i stół jadalny z krzesłami.' }
  };
  (LAYERS.hps_areas || []).forEach(function (area) {
    var t = HPS_AREA[area.id] || { color: '#546e7a', description: '' };
    PLAN.elements.push({ type: 'area', id: 'hps-' + area.id, layers: ['hps'], status: 'planned', room: 'salon',
      name: 'Obszar HPS: ' + area.name + ' (' + area.id + ')', poly: area.poly, letter: area.name, plain: true, labelSize: 10,
      label: area.label, xy: area.label, color: t.color, dash: '5 3',
      description: t.description + ' Wartość „' + area.id + '” encji sensor.hps_<osoba>_pomieszczenie w Home Assistant. Granice orientacyjne, z histerezą ok. 0,3–0,5 m.',
      links: [L('DESIGN-hps.md — rozdz. 4.1', HPS)] });
  });
})();
