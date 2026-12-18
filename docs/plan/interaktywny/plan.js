/* Interaktywny plan mieszkania — Alfred.
 * Bez zależności i bez serwera: wystarczy otworzyć index.html w przeglądarce (także z pliku).
 * Geometria, warstwy i urządzenia: dane.js.
 */
(function () {
  'use strict';

  const D = window.PLAN_DANE;
  if (!D) {
    document.getElementById('obszar').textContent = 'Nie udało się wczytać danych planu (dane.js).';
    return;
  }

  const NS = 'http://www.w3.org/2000/svg';
  const S = D.meta.skala;                 // metry na piksel rzutu
  const K = D.kolory;
  const FONT = 'system-ui, -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif';
  const STATUSY = ['istnieje', 'planowane', 'propozycja'];
  const NAZWA_STATUSU = { istnieje: 'istnieje', planowane: 'planowane', propozycja: 'propozycja' };
  const MIN_W = 70, MAX_W = 2600;

  const svg = document.getElementById('plan');
  const dymek = document.getElementById('dymek');
  const karta = document.getElementById('szczegoly');
  const pomiarBox = document.getElementById('pomiar');
  const poleSzukaj = document.getElementById('szukaj');
  const wyniki = document.getElementById('wyniki');

  const PELNY = { x: D.widok[0], y: D.widok[1], w: D.widok[2], h: D.widok[3] };
  const WARSTWY = new Map(D.warstwy.map((w) => [w.id, w]));
  const POKOJE = new Map(D.pomieszczenia.map((p) => [p.id, p]));
  const ELEMENTY = new Map(D.elementy.map((e) => [e.id, e]));

  const stan = {
    warstwy: new Set(),
    statusy: new Set(STATUSY),
    zasiegi: true,
    etykiety: true,
    krycieMebli: 0.55,
    widok: null,
    v: Object.assign({}, PELNY),
    wybrany: null,
    pokoj: null
  };

  // ===================================================================== pomocnicze
  function el(tag, attrs, parent) {
    const n = document.createElementNS(NS, tag);
    if (attrs) {
      for (const k in attrs) {
        if (attrs[k] !== undefined && attrs[k] !== null && attrs[k] !== false) n.setAttribute(k, attrs[k]);
      }
    }
    if (parent) parent.appendChild(n);
    return n;
  }

  function h(tag, attrs, parent, text) {
    const n = document.createElement(tag);
    if (attrs) {
      for (const k in attrs) {
        const v = attrs[k];
        if (v === undefined || v === null || v === false) continue;
        if (k === 'class') n.className = v;
        else if (k.slice(0, 2) === 'on' && typeof v === 'function') n.addEventListener(k.slice(2), v);
        else n.setAttribute(k, v);
      }
    }
    if (text !== undefined) n.textContent = text;
    if (parent) parent.appendChild(n);
    return n;
  }

  function wyczysc(n) { while (n.firstChild) n.removeChild(n.firstChild); }
  function pts(lista) { return lista.map((p) => p[0] + ',' + p[1]).join(' '); }
  function ogranicz(v, a, b) { return Math.max(a, Math.min(b, v)); }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => (
      { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }
  function liczba(n, miejsca) { return n.toFixed(miejsca === undefined ? 2 : miejsca).replace('.', ','); }
  function normalizuj(s) {
    return String(s || '').toLowerCase().replace(/ł/g, 'l').normalize('NFD').replace(/[\u0300-\u036f]/g, '');
  }

  function wWielokacie(x, y, poly) {
    let w = false;
    for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
      const xi = poly[i][0], yi = poly[i][1], xj = poly[j][0], yj = poly[j][1];
      if (((yi > y) !== (yj > y)) && (x < (xj - xi) * (y - yi) / (yj - yi) + xi)) w = !w;
    }
    return w;
  }

  function pokojDla(def) {
    if (def.pomieszczenie) return POKOJE.get(def.pomieszczenie) || null;
    if (!def.xy) return null;
    return D.pomieszczenia.find((p) => wWielokacie(def.xy[0], def.xy[1], p.poly)) || null;
  }

  function kolorWarstwy(id) { const w = WARSTWY.get(id); return w ? w.kolor : '#888'; }

  // ===================================================================== definicje SVG
  const defs = el('defs', null, svg);

  function idKoloru(k) { return k.replace(/[^0-9a-z]/gi, ''); }

  function wzorKreski(kolor) {
    const id = 'kreski-' + idKoloru(kolor);
    if (!document.getElementById(id)) {
      const p = el('pattern', { id, width: 6, height: 6, patternUnits: 'userSpaceOnUse', patternTransform: 'rotate(45)' }, defs);
      el('line', { x1: 0, y1: 0, x2: 0, y2: 6, stroke: kolor, 'stroke-width': 1.4, 'stroke-opacity': 0.8 }, p);
    }
    return 'url(#' + id + ')';
  }

  function wzorKrata(kolor) {
    const id = 'krata-' + idKoloru(kolor);
    if (!document.getElementById(id)) {
      const p = el('pattern', { id, width: 7, height: 7, patternUnits: 'userSpaceOnUse', patternTransform: 'rotate(45)' }, defs);
      el('path', { d: 'M 0 0 V 7 M 0 0 H 7', stroke: kolor, 'stroke-width': 1, 'stroke-opacity': 0.75, fill: 'none' }, p);
    }
    return 'url(#' + id + ')';
  }

  function grot(kolor) {
    const id = 'grot-' + idKoloru(kolor);
    if (!document.getElementById(id)) {
      const m = el('marker', { id, viewBox: '0 0 10 10', refX: 9, refY: 5, markerWidth: 6, markerHeight: 6,
        orient: 'auto-start-reverse', markerUnits: 'strokeWidth' }, defs);
      el('path', { d: 'M 0 0 L 10 5 L 0 10 z', fill: kolor }, m);
    }
    return 'url(#' + id + ')';
  }

  // smukły grot linii wymiarowej (jak w planie PDF)
  function grotWymiaru(kolor) {
    const id = 'grotw-' + idKoloru(kolor);
    if (!document.getElementById(id)) {
      const m = el('marker', { id, viewBox: '0 0 10 10', refX: 10, refY: 5, markerWidth: 7, markerHeight: 7,
        orient: 'auto-start-reverse', markerUnits: 'strokeWidth' }, defs);
      el('path', { d: 'M 0 1.8 L 10 5 L 0 8.2 z', fill: kolor }, m);
    }
    return 'url(#' + id + ')';
  }

  // rury ogrzewania podłogowego: poziome linie co ok. 10 cm
  function wzorRury(kolor) {
    const id = 'rury-' + idKoloru(kolor);
    if (!document.getElementById(id)) {
      const p = el('pattern', { id, width: 8, height: 5.8, patternUnits: 'userSpaceOnUse' }, defs);
      el('line', { x1: 0, y1: 2.9, x2: 8, y2: 2.9, stroke: kolor, 'stroke-width': 0.9, 'stroke-opacity': 0.5 }, p);
    }
    return 'url(#' + id + ')';
  }

  (function podlogi() {
    const t = 0.3 / S;                         // płytki 30 × 30 cm
    const p = el('pattern', { id: 'wzor-plytki', width: t, height: t, patternUnits: 'userSpaceOnUse', x: 712, y: 222 }, defs);
    el('rect', { width: t, height: t, fill: K.podlogaLazienka }, p);
    el('path', { d: `M ${t} 0 V ${t} M 0 ${t} H ${t}`, stroke: '#cad7df', 'stroke-width': 0.6, fill: 'none' }, p);
    const d = 0.12 / S;                        // deski co 12 cm
    const q = el('pattern', { id: 'wzor-deski', width: d, height: 10, patternUnits: 'userSpaceOnUse', x: 848, y: 600 }, defs);
    el('rect', { width: d, height: 10, fill: K.podlogaBalkon }, q);
    el('line', { x1: d, y1: 0, x2: d, y2: 10, stroke: '#d6d6d6', 'stroke-width': 0.7 }, q);
    D.pomieszczenia.forEach((pk) => {
      const c = el('clipPath', { id: 'clip-' + pk.id }, defs);
      el('polygon', { points: pts(pk.poly) }, c);
    });
  })();

  const G = {};
  ['podklad', 'meble', 'pokoje', 'obszary', 'zasiegi', 'strefy', 'opisy', 'linie', 'urzadzenia', 'linijka'].forEach((n) => {
    G[n] = el('g', { id: 'g-' + n }, svg);
  });

  // ===================================================================== prymitywy
  function tekst(pr, parent, klasa) {
    const size = pr.size || 7.2;
    const halo = pr.halo !== false;
    const t = el('text', {
      x: pr.x, y: pr.y,
      'font-size': size,
      'font-family': FONT,
      'font-weight': pr.bold ? 700 : null,
      'font-style': pr.italic ? 'italic' : null,
      fill: pr.color || '#5a5a5a',
      'text-anchor': pr.anchor || 'middle',
      'dominant-baseline': 'central',
      transform: pr.rot ? `rotate(${pr.rot} ${pr.x} ${pr.y})` : null,
      stroke: halo ? '#fff' : null,
      'stroke-width': halo ? Math.max(1.8, size * 0.34) : null,
      'stroke-linejoin': halo ? 'round' : null,
      'paint-order': halo ? 'stroke' : null,
      class: klasa
    }, parent);
    const linie = String(pr.t).split('\n');
    if (linie.length === 1) {
      t.textContent = linie[0];
    } else {
      linie.forEach((ln, i) => {
        el('tspan', { x: pr.x, dy: i === 0 ? (-(linie.length - 1) * 0.6) + 'em' : '1.2em' }, t).textContent = ln;
      });
    }
    return t;
  }

  function prostokat(pr, parent) {
    return el('rect', {
      x: Math.min(pr.x1, pr.x2), y: Math.min(pr.y1, pr.y2),
      width: Math.abs(pr.x2 - pr.x1), height: Math.abs(pr.y2 - pr.y1),
      rx: pr.rx, fill: pr.fill || 'none', stroke: pr.stroke || 'none',
      'stroke-width': pr.sw, 'stroke-dasharray': pr.dash
    }, parent);
  }

  function rysuj(pr, parent) {
    switch (pr.p) {
      case 'rect': return prostokat(pr, parent);
      case 'poly':
        return el('polygon', { points: pts(pr.pts), fill: pr.fill || 'none', stroke: pr.stroke || 'none',
          'stroke-width': pr.sw, 'stroke-linejoin': 'round' }, parent);
      case 'circle':
        return el('circle', { cx: pr.cx, cy: pr.cy, r: pr.r, fill: pr.fill || 'none', stroke: pr.stroke || 'none',
          'stroke-width': pr.sw, 'stroke-dasharray': pr.dash }, parent);
      case 'ellipse':
        return el('ellipse', { cx: pr.cx, cy: pr.cy, rx: pr.rx, ry: pr.ry, fill: pr.fill || 'none', stroke: pr.stroke || 'none',
          'stroke-width': pr.sw }, parent);
      case 'line':
        return el('line', { x1: pr.x1, y1: pr.y1, x2: pr.x2, y2: pr.y2, stroke: pr.stroke || '#555',
          'stroke-width': pr.sw || 1, 'stroke-dasharray': pr.dash, 'stroke-linecap': 'butt' }, parent);
      case 'strzalka': {
        const k = pr.stroke || '#555';
        return el('line', { x1: pr.x1, y1: pr.y1, x2: pr.x2, y2: pr.y2, stroke: k, 'stroke-width': pr.sw || 1,
          'marker-end': grot(k) }, parent);
      }
      case 'text': return tekst(pr, parent);
      case 'szafa': {
        const g = el('g', null, parent);
        prostokat({ x1: pr.x1, y1: pr.y1, x2: pr.x2, y2: pr.y2, fill: K.szafa, stroke: K.drewnoKrawedz, sw: 0.9 }, g);
        el('line', { x1: pr.x1, y1: pr.y1, x2: pr.x2, y2: pr.y2, stroke: K.szafaLinia, 'stroke-width': 0.7 }, g);
        el('line', { x1: pr.x1, y1: pr.y2, x2: pr.x2, y2: pr.y1, stroke: K.szafaLinia, 'stroke-width': 0.7 }, g);
        const wysoka = (pr.y2 - pr.y1) > 1.5 * (pr.x2 - pr.x1);
        tekst({ x: (pr.x1 + pr.x2) / 2, y: (pr.y1 + pr.y2) / 2, t: pr.t || 'szafa', size: 7.2, rot: wysoka ? -90 : 0 }, g);
        return g;
      }
      case 'krzeslo': {
        const s = pr.s || 8;
        return el('rect', { x: pr.cx - s, y: pr.cy - s, width: 2 * s, height: 2 * s, rx: 2.9,
          fill: '#b39069', stroke: '#7a5c3a', 'stroke-width': 0.7 }, parent);
      }
      case 'grupa': {
        const g = el('g', { transform: `rotate(${pr.rot} ${pr.cx} ${pr.cy})` }, parent);
        pr.items.forEach((i) => rysuj(i, g));
        return g;
      }
      case 'wymiar': {
        const g = el('g', null, parent);
        const k = '#6b6b6b';
        el('line', { x1: pr.x1, y1: pr.y1, x2: pr.x2, y2: pr.y2, stroke: k, 'stroke-width': 0.9,
          'marker-start': grot(k), 'marker-end': grot(k) }, g);
        tekst({ x: (pr.x1 + pr.x2) / 2, y: pr.y1 - 7, t: pr.t, size: 7.2, color: k }, g);
        return g;
      }
      case 'podzialka': {
        const g = el('g', null, parent);
        const seg = 0.5 / S, wys = 0.08 / S;
        for (let i = 0; i < 4; i++) {
          el('rect', { x: pr.x + i * seg, y: pr.y - wys, width: seg, height: wys,
            fill: i % 2 ? '#fff' : '#111', stroke: '#111', 'stroke-width': 0.8 }, g);
        }
        ['0', '0,5', '1', '1,5', '2 m'].forEach((t, i) => {
          tekst({ x: pr.x + i * seg, y: pr.y + 9, t, size: 8.2, color: '#222', halo: false }, g);
        });
        return g;
      }
      default:
        return null;
    }
  }

  // ===================================================================== symbole urządzeń
  function wielokat(x, y, r, n, start) {
    const out = [];
    for (let i = 0; i < n; i++) {
      const a = (start + i * 360 / n) * Math.PI / 180;
      out.push([x + r * Math.cos(a), y + r * Math.sin(a)]);
    }
    return out;
  }

  function gwiazda(x, y, R, r) {
    const out = [];
    for (let i = 0; i < 10; i++) {
      const a = (-90 + i * 36) * Math.PI / 180;
      const rr = i % 2 ? r : R;
      out.push([x + rr * Math.cos(a), y + rr * Math.sin(a)]);
    }
    return out;
  }

  function krzyzyk(x, y, a) {
    const t = a * 0.36;
    const p = [[-a, -a + t], [-a + t, -a], [0, -t], [a - t, -a], [a, -a + t], [t, 0],
      [a, a - t], [a - t, a], [0, t], [-a + t, a], [-a, a - t], [-t, 0]];
    return 'M ' + p.map((q) => (x + q[0]).toFixed(2) + ' ' + (y + q[1]).toFixed(2)).join(' L ') + ' Z';
  }

  function kierunek(def, domyslny) { return typeof def.kierunek === 'number' ? def.kierunek : (domyslny || 0); }

  // punkty ikony w układzie lokalnym (jednostka = rozmiar, ikona skierowana w prawo)
  function lokalne(x, y, s, lista) { return pts(lista.map((p) => [(x + p[0] * s).toFixed(2), (y + p[1] * s).toFixed(2)])); }

  function symbol(def, parent) {
    const x = def.xy[0], y = def.xy[1];
    const s = def.rozmiar || 9, r = s / 2;
    const fill = def.kolor || '#888';
    const obrys = def.obrys || '#1a1a1a';
    const bialy = obrys === '#fff' || obrys === 'white';
    const a = { fill, stroke: obrys, 'stroke-width': bialy ? 1.4 : 0.9, 'stroke-linejoin': 'round', class: 'ksztalt' };

    if (def.status === 'planowane' || def.status === 'propozycja') {
      el('circle', { cx: x, cy: y, r: r + 3.4, fill: 'none', stroke: bialy ? fill : obrys, 'stroke-width': 1.1,
        'stroke-dasharray': def.status === 'planowane' ? '3.2 2' : '1.1 1.9', 'stroke-linecap': 'round' }, parent);
    }

    switch (def.symbol) {
      case 'kwadrat':
        el('rect', Object.assign({ x: x - r, y: y - r, width: s, height: s, rx: s * 0.12 }, a), parent); break;
      case 'romb':
        el('polygon', Object.assign({ points: pts([[x, y - r * 1.25], [x + r * 1.25, y], [x, y + r * 1.25], [x - r * 1.25, y]]) }, a), parent); break;
      case 'trojkat':
        el('polygon', Object.assign({ points: pts([[x - r * 1.1, y - r * 0.8], [x + r * 1.1, y - r * 0.8], [x, y + r * 1.1]]) }, a), parent); break;
      case 'pieciokat':
        el('polygon', Object.assign({ points: pts(wielokat(x, y, r * 1.12, 5, -90)) }, a), parent); break;
      case 'szesciokat':
        el('polygon', Object.assign({ points: pts(wielokat(x, y, r * 1.12, 6, -90)) }, a), parent); break;
      case 'gwiazda':
        el('polygon', Object.assign({ points: pts(gwiazda(x, y, r * 1.15, r * 0.5)) }, a), parent); break;
      case 'x':
        el('path', Object.assign({ d: krzyzyk(x, y, r) }, a), parent); break;
      case 'litera':
        el('circle', Object.assign({ cx: x, cy: y, r }, a), parent);
        tekst({ x, y: y + 0.4, t: def.litera || '?', size: s * 0.62, bold: true, color: obrys, halo: false }, parent);
        break;
      case 'rack': {
        const g = el('g', { class: 'ksztalt' }, parent);
        el('rect', { x: x - r, y: y - r * 1.3, width: s, height: s * 1.3, rx: 1.5, fill, stroke: '#263238', 'stroke-width': 0.9 }, g);
        for (let i = 1; i <= 3; i++) {
          const yy = y - r * 1.3 + i * s * 1.3 / 4;
          el('line', { x1: x - r + 2, y1: yy, x2: x + r - 2, y2: yy, stroke: '#cfd8dc', 'stroke-width': 0.9 }, g);
        }
        break;
      }
      case 'kamera': {
        // korpus i obiektyw skierowany zgodnie z polem „kierunek” (0° = w prawo, 90° = w górę rysunku)
        const g = el('g', { class: 'ksztalt', transform: `rotate(${-kierunek(def)} ${x} ${y})` }, parent);
        el('polygon', { points: lokalne(x, y, s, [[-0.5, -0.32], [0.18, -0.32], [0.18, 0.32], [-0.5, 0.32]]), fill,
          stroke: obrys, 'stroke-width': 0.9, 'stroke-linejoin': 'round' }, g);
        el('polygon', { points: lokalne(x, y, s, [[0.18, -0.18], [0.55, -0.34], [0.55, 0.34], [0.18, 0.18]]), fill: obrys,
          stroke: obrys, 'stroke-width': 0.9, 'stroke-linejoin': 'round' }, g);
        break;
      }
      case 'pir': {
        // czujka PIR: podstawa przy ścianie i kopułka z soczewką skierowana w stronę dozorowanego obszaru
        const g = el('g', { class: 'ksztalt', transform: `rotate(${-kierunek(def)} ${x} ${y})` }, parent);
        const bx = x - 0.2 * s, R = 0.5 * s, r2 = 0.27 * s;
        el('rect', { x: x - 0.45 * s, y: y - R, width: 0.25 * s, height: s, fill: obrys, stroke: obrys, 'stroke-width': 0.6 }, g);
        el('path', { d: `M ${bx} ${y - R} A ${R} ${R} 0 0 1 ${bx} ${y + R} Z`, fill, stroke: obrys, 'stroke-width': 0.9,
          'stroke-linejoin': 'round' }, g);
        el('path', { d: `M ${bx} ${y - r2} A ${r2} ${r2} 0 0 1 ${bx} ${y + r2}`, fill: 'none', stroke: obrys, 'stroke-width': 0.6 }, g);
        break;
      }
      case 'oczko':
        el('circle', { cx: x, cy: y, r, fill: def.kolor || '#ffe14d', stroke: def.obrys || '#8a6d00', 'stroke-width': 0.7,
          class: 'ksztalt' }, parent);
        el('circle', { cx: x, cy: y, r: r * 0.38, fill: '#fffbe0' }, parent);
        break;
      case 'lampa': {
        // lampa wisząca: symbol punktu świetlnego (kółko z krzyżykiem)
        const k = def.obrys || '#d62828', d = r * 0.62;
        const g = el('g', { class: 'ksztalt' }, parent);
        el('circle', { cx: x, cy: y, r, fill: '#fff', stroke: k, 'stroke-width': 1.2 }, g);
        el('path', { d: `M ${x - d} ${y - d} L ${x + d} ${y + d} M ${x - d} ${y + d} L ${x + d} ${y - d}`, stroke: k,
          'stroke-width': 1.1 }, g);
        break;
      }
      case 'kinkiet': {
        // kinkiet: półkole płaską stroną przy ścianie, wypukłe w stronę pomieszczenia (domyślnie w górę)
        const g = el('g', { class: 'ksztalt', transform: `rotate(${-kierunek(def, 90)} ${x} ${y})` }, parent);
        el('path', { d: `M ${x} ${y - r} A ${r} ${r} 0 0 1 ${x} ${y + r} Z`, fill, stroke: obrys, 'stroke-width': 0.9 }, g);
        break;
      }
      default:
        el('circle', Object.assign({ cx: x, cy: y, r }, a), parent);
    }

    if (def.orientacyjnie) odznakaOrientacyjna(x + r * 0.95 + 2.2, y - r * 0.95 - 2.2, parent);
  }

  function odznakaOrientacyjna(bx, by, parent) {
    el('circle', { cx: bx, cy: by, r: 3.1, fill: '#fff', stroke: '#7e57c2', 'stroke-width': 0.8 }, parent);
    tekst({ x: bx, y: by + 0.2, t: '?', size: 4.6, bold: true, color: '#5b3a9e', halo: false }, parent);
  }

  // ===================================================================== podkład, meble, opisy
  function okno(o, g) {
    prostokat({ x1: o.x1, y1: o.y1, x2: o.x2, y2: o.y2, fill: '#fff' }, g);
    const lin = (x1, y1, x2, y2, k, w) => el('line', { x1, y1, x2, y2, stroke: k, 'stroke-width': w }, g);
    if (o.o === 'v') {
      [0.35, 0.65].forEach((f) => { const x = o.x1 + (o.x2 - o.x1) * f; lin(x, o.y1, x, o.y2, K.szklo, 1.2); });
      lin(o.x1, o.y1, o.x2, o.y1, K.sciana, 0.8);
      lin(o.x1, o.y2, o.x2, o.y2, K.sciana, 0.8);
    } else {
      [0.35, 0.65].forEach((f) => { const y = o.y1 + (o.y2 - o.y1) * f; lin(o.x1, y, o.x2, y, K.szklo, 1.2); });
      lin(o.x1, o.y1, o.x1, o.y2, K.sciana, 0.8);
      lin(o.x2, o.y1, o.x2, o.y2, K.sciana, 0.8);
    }
  }

  function drzwi(d, g) {
    const hx = d.z[0], hy = d.z[1], cx = d.do[0], cy = d.do[1];
    const vx = cx - hx, vy = cy - hy, r = Math.hypot(vx, vy);
    const a = d.kat * Math.PI / 180, c = Math.cos(a), s = Math.sin(a);
    // obrót na ekranie: ccw = przeciwnie do ruchu wskazówek zegara (oś y w dół)
    const ex = d.ccw ? hx + vx * c + vy * s : hx + vx * c - vy * s;
    const ey = d.ccw ? hy - vx * s + vy * c : hy + vx * s + vy * c;
    el('line', { x1: hx, y1: hy, x2: ex, y2: ey, stroke: '#5b5b5b', 'stroke-width': 1.8, 'stroke-linecap': 'round' }, g);
    el('path', { d: `M ${cx} ${cy} A ${r} ${r} 0 0 ${d.ccw ? 0 : 1} ${ex.toFixed(2)} ${ey.toFixed(2)}`,
      fill: 'none', stroke: '#9a9a9a', 'stroke-width': 0.8 }, g);
  }

  function rysujPodklad() {
    const g = G.podklad;
    el('polygon', { points: pts(D.sciany), fill: K.sciana, stroke: K.sciana, 'stroke-width': 1, 'stroke-linejoin': 'round' }, g);
    D.pomieszczenia.forEach((p) => {
      el('polygon', { points: pts(p.poly), fill: p.podloga || K.podloga, stroke: '#2a2a2a', 'stroke-width': 0.5 }, g);
    });
    D.okna.forEach((o) => okno(o, g));
    D.otwory.forEach((o) => {
      if (o.poly) el('polygon', { points: pts(o.poly), fill: K.podloga }, g);
      else prostokat({ x1: o[0], y1: o[1], x2: o[2], y2: o[3], fill: K.podloga }, g);
    });
    D.drzwi.forEach((d) => drzwi(d, g));
    D.szklo.linie.forEach((l) => {
      el('line', { x1: l[0][0], y1: l[0][1], x2: l[1][0], y2: l[1][1], stroke: K.szklo, 'stroke-width': 2.6 }, g);
    });
    D.szklo.skrzydla.forEach((r) => prostokat({ x1: r[0], y1: r[1], x2: r[2], y2: r[3], fill: '#d9f0fb', stroke: K.szklo, sw: 1.1 }, g));
  }

  function rysujOpisy() {
    const g = G.opisy;
    D.pomieszczenia.forEach((p) => {
      tekst({ x: p.etykieta[0], y: p.etykieta[1], t: p.nazwa, size: 11.8, bold: true, color: K.tekst }, g);
      const pod = p.podpis || p.pow;
      if (pod) tekst({ x: p.etykieta[0], y: p.etykieta[1] + 15.5, t: pod, size: 8.8, color: '#555' }, g);
    });
    D.opisy.forEach((pr) => rysuj(pr, g));
  }

  function rysujPokoje() {
    D.pomieszczenia.forEach((p) => {
      const n = el('polygon', { points: pts(p.poly), fill: 'transparent', class: 'pokoj', 'data-id': p.id }, G.pokoje);
      n.addEventListener('pointerenter', (e) => {
        if (trybLinijki()) return;
        pokazDymek(`<strong>${esc(p.nazwa)}</strong><span class="d-meta">${esc(p.pow || p.podpis || '')}</span>`, e);
      });
      n.addEventListener('pointermove', przesunDymek);
      n.addEventListener('pointerleave', ukryjDymek);
      n.addEventListener('click', () => { if (!zablokujKlik()) pokazPokoj(p); });
    });
  }

  // ===================================================================== elementy warstw
  const rejestr = [];

  function wycinek(x, y, r, od, doK) {
    const a1 = od * Math.PI / 180, a2 = doK * Math.PI / 180;
    const x1 = x + r * Math.cos(a1), y1 = y - r * Math.sin(a1);
    const x2 = x + r * Math.cos(a2), y2 = y - r * Math.sin(a2);
    const rozp = ((doK - od) % 360 + 360) % 360;
    return `M ${x} ${y} L ${x1.toFixed(2)} ${y1.toFixed(2)} A ${r} ${r} 0 ${rozp > 180 ? 1 : 0} 0 ${x2.toFixed(2)} ${y2.toFixed(2)} Z`;
  }

  function kolo(x, y, r) {
    return `M ${x - r} ${y} a ${r} ${r} 0 1 0 ${2 * r} 0 a ${r} ${r} 0 1 0 ${-2 * r} 0 Z`;
  }

  function rysujZasieg(def) {
    const z = def.zasieg, x = def.xy[0], y = def.xy[1], r = z.r_m / S;
    const g = el('g', { class: 'zasieg', 'data-id': def.id }, G.zasiegi);
    const d = z.ksztalt === 'kolo' ? kolo(x, y, r) : wycinek(x, y, r, z.od, z.do);
    const clip = z.przyciecie ? `url(#clip-${z.przyciecie})` : null;
    el('path', { d, fill: z.kolor, 'fill-opacity': z.krycie || 0.14, stroke: 'none', 'clip-path': clip }, g);
    if (z.obrys) el('path', { d, fill: 'none', stroke: z.kolor, 'stroke-width': 1, 'stroke-opacity': 0.8, 'clip-path': clip }, g);
    (z.rozlanie || []).forEach((pid) => {
      el('path', { d, fill: wzorKreski(z.kolor), stroke: 'none', 'clip-path': `url(#clip-${pid})` }, g);
    });
    return g;
  }

  function rysujEtykiete(def, g) {
    const e = def.etykieta;
    const x = def.xy[0], y = def.xy[1];
    const dx = e.dx || 0, dy = e.dy === undefined ? 13 : e.dy;
    const tx = x + dx, ty = y + dy;
    const ge = el('g', { class: 'etykieta' }, g);
    const kolor = e.kolor || '#444';
    const odl = Math.hypot(dx, dy);
    if (odl > 20 && !e.ramka) {
      const r0 = (def.rozmiar || 9) / 2 + 2.5;
      el('line', { x1: x + dx / odl * r0, y1: y + dy / odl * r0, x2: tx, y2: ty, stroke: kolor,
        'stroke-width': 0.6, 'stroke-opacity': 0.85 }, ge);
    }
    const t = tekst({ x: tx, y: ty, t: e.tekst, size: e.size || 7.8, color: kolor, bold: !!e.bold,
      italic: !!def.orientacyjnie, halo: !e.ramka }, ge);
    if (e.ramka) {
      try {
        const b = t.getBBox();
        const ramka = el('rect', { x: b.x - 2.5, y: b.y - 1, width: b.width + 5, height: b.height + 2, rx: 2.5,
          fill: '#fff', 'fill-opacity': 0.88 }, null);
        ge.insertBefore(ramka, t);
      } catch (err) { /* getBBox niedostępne — bez ramki */ }
    }
  }

  function rysujUrzadzenie(def) {
    const g = el('g', { class: 'urzadzenie', 'data-id': def.id, tabindex: 0, role: 'button', 'aria-label': def.nazwa }, G.urzadzenia);
    if (def.rysunek) {
      const gr = el('g', { class: 'ksztalt' }, g);
      def.rysunek.forEach((pr) => rysuj(pr, gr));
      if (def.orientacyjnie && !def.symbol) odznakaOrientacyjna(def.xy[0] + 11, def.xy[1] - 11, g);
    }
    if (def.symbol) symbol(def, g);
    if (def.etykieta) rysujEtykiete(def, g);
    const r = (def.rozmiar || (def.rysunek ? 18 : 9)) / 2 + 6;
    el('circle', { cx: def.xy[0], cy: def.xy[1], r, class: 'pierscien', fill: 'none', stroke: '#ff006e',
      'stroke-width': 2.2, display: 'none' }, g);

    g.addEventListener('pointerenter', (e) => {
      if (trybLinijki()) return;
      const pk = pokojDla(def);
      pokazDymek(`<strong>${esc(def.nazwa)}</strong>` +
        `<span class="d-meta">${esc(NAZWA_STATUSU[def.status] || '')}${pk ? ' · ' + esc(pk.nazwa) : ' · poza mieszkaniem'}` +
        `${def.orientacyjnie ? ' · położenie orientacyjne' : ''}</span>`, e);
    });
    g.addEventListener('pointermove', przesunDymek);
    g.addEventListener('pointerleave', ukryjDymek);
    g.addEventListener('click', (e) => { if (zablokujKlik()) return; e.stopPropagation(); wybierz(def.id); });
    g.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); wybierz(def.id); } });
    return g;
  }

  function rysujStrefe(def) {
    const g = el('g', { class: 'strefa', 'data-id': def.id }, G.strefy);
    const fill = def.wzor === 'krata' ? wzorKrata(def.kolor) : wzorKreski(def.kolor);
    def.pomieszczenia.forEach((pid) => {
      const p = POKOJE.get(pid);
      if (p) el('polygon', { points: pts(p.poly), fill, stroke: 'none' }, g);
    });
    (def.etykiety || []).forEach((e) => {
      tekst({ x: e.xy[0], y: e.xy[1], t: e.t, size: 7.8, italic: true, color: e.kolor || '#5f5f5f' }, g);
    });
    podepnijInfo(g, def);
    return g;
  }

  function rysujLinie(def) {
    const g = el('g', { class: 'linia', 'data-id': def.id }, G.linie);
    el('line', { x1: def.od[0], y1: def.od[1], x2: def.do[0], y2: def.do[1], stroke: def.kolor || '#555',
      'stroke-width': 1, 'stroke-dasharray': '3 3' }, g);
    const t = def.t === undefined ? 0.5 : def.t;
    const odl = Math.hypot(def.do[0] - def.od[0], def.do[1] - def.od[1]) * S;
    tekst({ x: def.od[0] + (def.do[0] - def.od[0]) * t + (def.dx || 0), y: def.od[1] + (def.do[1] - def.od[1]) * t + (def.dy || 0),
      t: def.tekst || ('≈ ' + liczba(odl, 1) + ' m'), size: 8.2, color: '#333' }, g);
    podepnijInfo(g, Object.assign({ opis: 'Odległość w linii prostej: ' + liczba(odl, 2) + ' m.' }, def));
    return g;
  }

  function rysujNotatke(def) {
    const g = el('g', { class: 'notatka', 'data-id': def.id }, G.linie);
    const x = def.xy[0], y = def.xy[1], dx = def.dx || 0, dy = def.dy || 0;
    const tx = x + dx, ty = y + dy;
    let r0 = 0;
    if (def.kolo_m) {
      r0 = def.kolo_m / S;
      el('circle', { cx: x, cy: y, r: r0, fill: 'none', stroke: def.kolor, 'stroke-width': 1.2, 'stroke-dasharray': '4 3' }, g);
    }
    const odl = Math.hypot(dx, dy);
    if (odl > 4) {
      el('line', { x1: x + dx / odl * r0, y1: y + dy / odl * r0, x2: tx, y2: ty, stroke: def.kolor,
        'stroke-width': 0.6 }, g);
    }
    tekst({ x: tx, y: ty, t: def.tekst, size: 7.6, italic: true, color: def.kolor }, g);
    podepnijInfo(g, def);
    return g;
  }

  // wymiar z planu PDF: linie pomocnicze od krawędzi ściany, linia wymiarowa z grotami, wartość w cm
  function rysujWymiar(def) {
    const g = el('g', { class: 'wymiar', 'data-id': def.id }, G.linie);
    const k = def.kolor || '#1f4fd8';
    [[def.e1, def.p1], [def.e2, def.p2]].forEach((para) => {
      const e = para[0], p = para[1];
      const dl = Math.hypot(p[0] - e[0], p[1] - e[1]);
      if (dl < 1e-6) return;
      const ux = (p[0] - e[0]) / dl, uy = (p[1] - e[1]) / dl;
      el('line', { x1: e[0], y1: e[1], x2: p[0] + ux * 1.5, y2: p[1] + uy * 1.5, stroke: k, 'stroke-width': 0.45,
        'stroke-opacity': 0.75 }, g);
    });
    el('line', { x1: def.p1[0], y1: def.p1[1], x2: def.p2[0], y2: def.p2[1], stroke: k, 'stroke-width': 0.7,
      'marker-start': grotWymiaru(k), 'marker-end': grotWymiaru(k) }, g);
    // szeroki, niewidoczny pas ułatwia najechanie na cienką linię
    el('line', { x1: def.p1[0], y1: def.p1[1], x2: def.p2[0], y2: def.p2[1], stroke: 'transparent', 'stroke-width': 7,
      class: 'pas' }, g);
    tekst({ x: def.t[0], y: def.t[1], t: def.tekst, size: 6.6, color: k, rot: def.rot || null }, g);
    podepnijInfo(g, def);
    return g;
  }

  // grupa jednakowych punktów (np. oczka w jednym pomieszczeniu) — jeden wpis w wyszukiwarce i karcie
  function rysujPunkty(def) {
    const g = el('g', { class: 'punkty', 'data-id': def.id }, G.urzadzenia);
    def.punkty.forEach((p) => symbol({ xy: p, symbol: def.symbol, kolor: def.kolor, obrys: def.obrys, rozmiar: def.rozmiar || 7 }, g));
    podepnijInfo(g, def);
    return g;
  }

  // obszar na podłodze: pętla ogrzewania podłogowego (wzór rur) albo obszar HPS (gładki); wypełnienie, obrys, etykieta i podpis
  function rysujObszar(def) {
    const g = el('g', { class: 'obszar', 'data-id': def.id }, G.obszary);
    el('polygon', { points: pts(def.poly), fill: def.kolor, 'fill-opacity': def.gladki ? 0.16 : 0.12, stroke: 'none' }, g);
    el('polygon', { points: pts(def.poly), fill: def.gladki ? 'none' : wzorRury(def.kolor), stroke: def.kolor, 'stroke-width': 1.2,
      'stroke-dasharray': def.dash || '6 3', 'stroke-linejoin': 'round', class: 'obrys' }, g);
    if (def.etykieta) {
      const r = def.rozmiarEtykiety || 19;
      tekst({ x: def.etykieta[0], y: def.etykieta[1], t: def.litera, size: r, bold: true, color: def.kolor }, g);
      if (def.podpis) tekst({ x: def.etykieta[0], y: def.etykieta[1] + r, t: def.podpis, size: 7.6, color: def.kolor }, g);
    }
    podepnijInfo(g, def);
    return g;
  }

  function podepnijInfo(g, def) {
    g.addEventListener('pointerenter', (e) => {
      if (trybLinijki()) return;
      pokazDymek(`<strong>${esc(def.nazwa || def.tekst)}</strong>${def.opis ? `<span class="d-meta">${esc(def.opis)}</span>` : ''}`, e);
    });
    g.addEventListener('pointermove', przesunDymek);
    g.addEventListener('pointerleave', ukryjDymek);
    g.addEventListener('click', (e) => {
      if (zablokujKlik()) return;
      e.stopPropagation();
      pokazInfo(def);
    });
  }

  // kolejność rysowania w obrębie grupy: sprzęty rysowane kształtem (pralka, zmywarka) pod znacznikami czujników
  function kolejnoscRysowania(def) {
    if (def.typ === 'urzadzenie' && def.rysunek && !def.symbol) return 0;
    if (def.typ === 'punkty') return 1;
    return 2;
  }

  function rysujElementy() {
    D.elementy.slice().sort((a, b) => kolejnoscRysowania(a) - kolejnoscRysowania(b)).forEach((def) => {
      const wpis = { def, g: null, gz: null };
      if (def.typ === 'urzadzenie') {
        wpis.g = rysujUrzadzenie(def);
        if (def.zasieg) wpis.gz = rysujZasieg(def);
      } else if (def.typ === 'strefa') wpis.g = rysujStrefe(def);
      else if (def.typ === 'linia') wpis.g = rysujLinie(def);
      else if (def.typ === 'notatka') wpis.g = rysujNotatke(def);
      else if (def.typ === 'wymiar') wpis.g = rysujWymiar(def);
      else if (def.typ === 'punkty') wpis.g = rysujPunkty(def);
      else if (def.typ === 'obszar') wpis.g = rysujObszar(def);
      if (wpis.g) rejestr.push(wpis);
    });
  }

  // ===================================================================== widoczność
  function widoczny(def) {
    const warstwa = def.warstwy.some((id) => stan.warstwy.has(id));
    const status = !def.status || stan.statusy.has(def.status);
    return warstwa && status;
  }

  function zastosuj() {
    G.meble.setAttribute('display', stan.warstwy.has('meble') ? 'inline' : 'none');
    G.meble.setAttribute('opacity', stan.krycieMebli);
    G.opisy.setAttribute('display', stan.warstwy.has('opisy') ? 'inline' : 'none');
    G.zasiegi.setAttribute('display', stan.zasiegi ? 'inline' : 'none');
    svg.classList.toggle('bez-etykiet', !stan.etykiety);
    rejestr.forEach((w) => {
      const v = widoczny(w.def);
      w.g.setAttribute('display', v ? 'inline' : 'none');
      if (w.gz) w.gz.setAttribute('display', v ? 'inline' : 'none');
    });
    odswiezPanel();
    odswiezLegende();
    zapiszAdres();
  }

  // liczba elementów warstwy: urządzenia, wymiary, pętle i pojedyncze punkty świetlne
  function liczElementy(idWarstwy) {
    return D.elementy.filter((d) => d.warstwy.indexOf(idWarstwy) >= 0).reduce((n, d) => {
      if (d.typ === 'urzadzenie' || d.typ === 'wymiar' || d.typ === 'obszar') return n + 1;
      if (d.typ === 'punkty') return n + d.punkty.length;
      return n;
    }, 0);
  }

  // ===================================================================== panel
  const checkboxyWarstw = new Map();

  function zbudujPanel() {
    const kontWidokow = document.getElementById('widoki');
    D.widoki.forEach((v) => {
      h('button', { type: 'button', class: 'widok', 'data-id': v.id, onclick: () => ustawWidok(v.id) }, kontWidokow, v.nazwa);
    });

    const lista = document.getElementById('lista-warstw');
    D.warstwy.forEach((w) => {
      const lab = h('label', { class: 'warstwa', title: w.opis || '' }, lista);
      const cb = h('input', { type: 'checkbox', 'data-id': w.id }, lab);
      cb.addEventListener('change', () => {
        if (cb.checked) stan.warstwy.add(w.id); else stan.warstwy.delete(w.id);
        stan.widok = null;
        zastosuj();
      });
      checkboxyWarstw.set(w.id, cb);
      h('span', { class: 'probka', style: 'background:' + w.kolor }, lab);
      h('span', { class: 'nazwa' }, lab, w.nazwa);
      const n = liczElementy(w.id);
      if (n) h('span', { class: 'licznik', title: 'liczba elementów w warstwie' }, lab, String(n));
    });

    document.getElementById('warstwy-wszystkie').addEventListener('click', () => {
      D.warstwy.forEach((w) => stan.warstwy.add(w.id));
      stan.widok = null;
      zastosuj();
    });
    document.getElementById('warstwy-zadne').addEventListener('click', () => {
      stan.warstwy = new Set();
      stan.widok = null;
      zastosuj();
    });

    document.querySelectorAll('.statusy input').forEach((cb) => {
      cb.addEventListener('change', () => {
        const s = cb.getAttribute('data-status');
        if (cb.checked) stan.statusy.add(s); else stan.statusy.delete(s);
        zastosuj();
      });
    });

    const cbZasiegi = document.getElementById('pokaz-zasiegi');
    cbZasiegi.addEventListener('change', () => { stan.zasiegi = cbZasiegi.checked; zastosuj(); });
    const cbEtykiety = document.getElementById('pokaz-etykiety');
    cbEtykiety.addEventListener('change', () => { stan.etykiety = cbEtykiety.checked; zastosuj(); });
    const suwak = document.getElementById('krycie-mebli');
    suwak.addEventListener('input', () => { stan.krycieMebli = suwak.value / 100; zastosuj(); });

    const stopka = document.getElementById('stopka');
    stopka.innerHTML =
      `<p>${esc(D.meta.zrodlo)} Skala: 1 px rzutu ≈ ${liczba(S * 100, 2)} cm. Góra rysunku = ściana z drzwiami wejściowymi.</p>` +
      `<p>Aktualizacja: ${esc(D.meta.aktualizacja)}. Dane: <code>dane.js</code> oraz <code>warstwy.js</code> (wymiary, światła, ogrzewanie — generowane z <code>warstwy.json</code>).</p>` +
      '<p><kbd>/</kbd> szukaj · <kbd>R</kbd> linijka · <kbd>F</kbd> dopasuj · <kbd>+</kbd> <kbd>−</kbd> zoom · <kbd>Esc</kbd> zamknij</p>';
  }

  function odswiezPanel() {
    checkboxyWarstw.forEach((cb, id) => {
      cb.checked = stan.warstwy.has(id);
      cb.parentElement.classList.toggle('wylaczona', !cb.checked);
    });
    document.querySelectorAll('.statusy input').forEach((cb) => { cb.checked = stan.statusy.has(cb.getAttribute('data-status')); });
    document.getElementById('pokaz-zasiegi').checked = stan.zasiegi;
    document.getElementById('pokaz-etykiety').checked = stan.etykiety;
    const suwak = document.getElementById('krycie-mebli');
    suwak.value = Math.round(stan.krycieMebli * 100);
    suwak.disabled = !stan.warstwy.has('meble');
    document.getElementById('krycie-wartosc').textContent = Math.round(stan.krycieMebli * 100) + '%';
    document.querySelectorAll('.widok').forEach((b) => b.classList.toggle('aktywny', b.getAttribute('data-id') === stan.widok));
  }

  function ustawWidok(id, bezZapisu) {
    const v = D.widoki.find((x) => x.id === id);
    if (!v) return;
    stan.widok = id;
    stan.warstwy = new Set(v.warstwy === '*' ? D.warstwy.map((w) => w.id) : v.warstwy);
    stan.statusy = new Set(STATUSY);
    if (typeof v.krycieMebli === 'number') stan.krycieMebli = v.krycieMebli;
    if (!bezZapisu) zastosuj();
  }

  // ----- legenda
  const LEGENDA_STATUSU = [
    { symbol: 'kolo', kolor: '#9aa5b1', obrys: '#fff', tekst: 'istnieje' },
    { symbol: 'kolo', kolor: '#9aa5b1', obrys: '#fff', status: 'planowane', tekst: 'planowane (kreskowany pierścień)' },
    { symbol: 'kolo', kolor: '#9aa5b1', obrys: '#fff', status: 'propozycja', tekst: 'propozycja (kropkowany pierścień)' },
    { symbol: 'kolo', kolor: '#9aa5b1', obrys: '#fff', orientacyjnie: true, tekst: 'położenie orientacyjne' }
  ];

  function rysujProbke(it, parent, cx, cy) {
    if (it.symbol) {
      symbol({ xy: [cx, cy], symbol: it.symbol, kolor: it.kolor, obrys: it.obrys, rozmiar: it.rozmiar || 10,
        litera: it.litera, status: it.status, orientacyjnie: it.orientacyjnie, kierunek: it.kierunek }, parent);
    } else if (it.wzor === 'wymiar') {
      el('line', { x1: cx - 9, y1: cy - 5, x2: cx - 9, y2: cy + 3, stroke: it.kolor, 'stroke-width': 0.7 }, parent);
      el('line', { x1: cx + 9, y1: cy - 5, x2: cx + 9, y2: cy + 3, stroke: it.kolor, 'stroke-width': 0.7 }, parent);
      el('line', { x1: cx - 9, y1: cy, x2: cx + 9, y2: cy, stroke: it.kolor, 'stroke-width': 1,
        'marker-start': grotWymiaru(it.kolor), 'marker-end': grotWymiaru(it.kolor) }, parent);
    } else if (it.wzor === 'obszar') {
      el('rect', { x: cx - 9, y: cy - 7, width: 18, height: 14, rx: 1.5, fill: it.kolor, 'fill-opacity': 0.14 }, parent);
      el('rect', { x: cx - 9, y: cy - 7, width: 18, height: 14, rx: 1.5, fill: wzorRury(it.kolor), stroke: it.kolor,
        'stroke-width': 1, 'stroke-dasharray': it.dash || '4 2' }, parent);
    } else if (it.wzor === 'obszar-gladki') {
      el('rect', { x: cx - 9, y: cy - 7, width: 18, height: 14, rx: 1.5, fill: it.kolor, 'fill-opacity': 0.16, stroke: it.kolor,
        'stroke-width': 1, 'stroke-dasharray': it.dash || '4 2' }, parent);
    } else if (it.wzor === 'zasieg') {
      el('rect', { x: cx - 9, y: cy - 6, width: 18, height: 12, rx: 2, fill: it.kolor, 'fill-opacity': 0.32 }, parent);
    } else if (it.wzor === 'kreski' || it.wzor === 'krata') {
      el('rect', { x: cx - 9, y: cy - 6, width: 18, height: 12, rx: 2,
        fill: it.wzor === 'krata' ? wzorKrata(it.kolor) : wzorKreski(it.kolor), stroke: it.kolor, 'stroke-width': 0.6 }, parent);
    } else if (it.wzor === 'linia') {
      el('line', { x1: cx - 9, y1: cy, x2: cx + 9, y2: cy, stroke: it.kolor, 'stroke-width': it.grubosc || 1.6,
        'stroke-dasharray': it.dash }, parent);
    } else if (it.wzor === 'prostokat') {
      el('rect', { x: cx - 7, y: cy - 7, width: 14, height: 14, rx: 2, fill: it.kolor, stroke: it.obrys || '#555',
        'stroke-width': 1, 'stroke-dasharray': it.dash }, parent);
    } else if (it.wzor === 'tekst') {
      tekst({ x: cx, y: cy, t: 'Aa', size: 9, italic: true, color: it.kolor, halo: false }, parent);
    }
  }

  function probkaLegendy(it) {
    const s = document.createElementNS(NS, 'svg');
    s.setAttribute('viewBox', '0 0 22 22');
    s.setAttribute('width', '22');
    s.setAttribute('height', '22');
    s.setAttribute('class', 'probka-legendy');
    s.setAttribute('aria-hidden', 'true');
    rysujProbke(it, s, 11, 11);
    return s;
  }

  function aktywneLegendy() {
    return D.warstwy.filter((w) => stan.warstwy.has(w.id) && w.legenda && w.legenda.length);
  }

  function odswiezLegende() {
    const box = document.getElementById('legenda');
    wyczysc(box);
    const aktywne = aktywneLegendy();
    if (!aktywne.length) {
      h('div', { class: 'pusta' }, box, 'Włącz warstwę z urządzeniami, żeby zobaczyć legendę.');
      return;
    }
    aktywne.forEach((w) => {
      h('h3', null, box, w.nazwa);
      const ul = h('ul', null, box);
      w.legenda.forEach((it) => {
        const li = h('li', null, ul);
        li.appendChild(probkaLegendy(it));
        h('span', null, li, it.tekst);
      });
    });
    h('h3', null, box, 'Status i położenie');
    const ul = h('ul', null, box);
    LEGENDA_STATUSU.forEach((it) => {
      const li = h('li', null, ul);
      li.appendChild(probkaLegendy(it));
      h('span', null, li, it.tekst);
    });
  }

  // ===================================================================== dymek i szczegóły
  function pokazDymek(html, e) {
    dymek.innerHTML = html;
    dymek.hidden = false;
    przesunDymek(e);
  }

  function przesunDymek(e) {
    if (dymek.hidden) return;
    const r = svg.getBoundingClientRect();
    let x = e.clientX - r.left + 14, y = e.clientY - r.top + 16;
    const w = dymek.offsetWidth, hh = dymek.offsetHeight;
    if (x + w > r.width - 8) x = e.clientX - r.left - w - 14;
    if (y + hh > r.height - 8) y = e.clientY - r.top - hh - 14;
    dymek.style.left = Math.max(4, x) + 'px';
    dymek.style.top = Math.max(4, y) + 'px';
  }

  function ukryjDymek() { dymek.hidden = true; }

  function tagStatusu(def) {
    return def.status ? `<span class="tag s-${def.status}">${esc(NAZWA_STATUSU[def.status])}</span>` : '';
  }

  function tagiWarstw(def) {
    return def.warstwy.map((id) => {
      const w = WARSTWY.get(id);
      return w ? `<span class="tag"><span class="kropka" style="background:${w.kolor}"></span>${esc(w.nazwa)}</span>` : '';
    }).join('');
  }

  function linkiHtml(def) {
    if (!def.linki || !def.linki.length) return '';
    return '<ul class="linki">' + def.linki.map((l) => `<li><a href="${esc(l.href)}" target="_blank" rel="noopener">${esc(l.tekst)} ↗</a></li>`).join('') + '</ul>';
  }

  function otworzKarte(html) {
    karta.innerHTML = '<button type="button" class="zamknij" aria-label="Zamknij">×</button>' + html;
    karta.hidden = false;
    karta.querySelector('.zamknij').addEventListener('click', zamknijKarte);
  }

  function zamknijKarte() {
    karta.hidden = true;
    ustawWybrany(null);
    ustawPokoj(null);
  }

  function ustawWybrany(id) {
    if (stan.wybrany) {
      const stary = svg.querySelector(`.urzadzenie[data-id="${CSS.escape(stan.wybrany)}"]`);
      if (stary) stary.classList.remove('wybrany');
    }
    stan.wybrany = id;
    if (id) {
      const nowy = svg.querySelector(`.urzadzenie[data-id="${CSS.escape(id)}"]`);
      if (nowy) nowy.classList.add('wybrany');
    }
    zapiszAdres();
  }

  function ustawPokoj(id) {
    svg.querySelectorAll('.pokoj.aktywny').forEach((n) => n.classList.remove('aktywny'));
    stan.pokoj = id;
    if (id) {
      const n = svg.querySelector(`.pokoj[data-id="${CSS.escape(id)}"]`);
      if (n) n.classList.add('aktywny');
    }
  }

  function wybierz(id) {
    const def = ELEMENTY.get(id);
    if (!def) return;
    ustawPokoj(null);
    ustawWybrany(id);
    const pk = pokojDla(def);
    const x = (def.xy[0] - D.meta.poczatek[0]) * S, y = (D.meta.poczatek[1] - def.xy[1]) * S;
    let zasieg = '';
    if (def.zasieg) {
      const z = def.zasieg;
      zasieg = `<p>Zasięg na planie: ok. ${liczba(z.r_m, 1)} m` +
        (z.ksztalt === 'wycinek' ? `, kąt ${Math.round(((z.do - z.od) % 360 + 360) % 360)}°` : '') + ' (orientacyjnie).</p>';
    }
    otworzKarte(
      `<div class="tagi">${tagiWarstw(def)}</div>` +
      `<h2>${esc(def.nazwa)}</h2>` +
      (def.model ? `<div class="model">${esc(def.model)}</div>` : '') +
      `<div class="tagi">${tagStatusu(def)}<span class="tag">${pk ? esc(pk.nazwa) : 'poza mieszkaniem'}</span>` +
      (def.orientacyjnie ? '<span class="tag orient">położenie orientacyjne</span>' : '') + '</div>' +
      (def.opis ? `<p>${esc(def.opis)}</p>` : '') +
      (def.uwagi ? `<p class="uwagi">${esc(def.uwagi)}</p>` : '') +
      zasieg + linkiHtml(def) +
      `<div class="wsp">Położenie: ${liczba(x, 2)} m od lewej ściany, ${liczba(y, 2)} m od dolnej ściany (narożnik sypialni przy oknie).</div>`
    );
  }

  function pokazInfo(def) {
    ustawWybrany(null);
    ustawPokoj(null);
    otworzKarte(
      `<div class="tagi">${tagiWarstw(def)}</div>` +
      `<h2>${esc(def.nazwa || def.tekst)}</h2>` +
      (def.opis ? `<p>${esc(def.opis)}</p>` : '') + linkiHtml(def)
    );
  }

  function pokazPokoj(p) {
    ustawWybrany(null);
    ustawPokoj(p.id);
    const urz = D.elementy.filter((d) => (d.typ === 'urzadzenie' || d.typ === 'punkty' || d.typ === 'obszar') &&
      pokojDla(d) === p);
    const grupy = new Map();
    urz.forEach((d) => {
      const w = d.warstwy[0];
      if (!grupy.has(w)) grupy.set(w, []);
      grupy.get(w).push(d);
    });
    let lista = '';
    D.warstwy.forEach((w) => {
      const g = grupy.get(w.id);
      if (!g) return;
      lista += `<div class="grupa"><h3>${esc(w.nazwa)}</h3>` + g.map((d) => (
        `<button type="button" data-id="${esc(d.id)}" class="${widoczny(d) ? '' : 'ukryte-urz'}">` +
        `<span class="kropka" style="display:inline-block;width:8px;height:8px;border-radius:50%;background:${w.kolor}"></span>` +
        `${esc(d.nazwa)}</button>`)).join('') + '</div>';
    });
    otworzKarte(
      `<h2>${esc(p.nazwa)}</h2>` +
      `<div class="model">${esc(p.pow || p.podpis || '')}</div>` +
      (p.opis ? `<p>${esc(p.opis)}</p>` : '') +
      (lista || '<p class="model">Brak urządzeń na planie.</p>')
    );
    karta.querySelectorAll('.grupa button').forEach((b) => {
      b.addEventListener('click', () => przejdzDo(b.getAttribute('data-id')));
    });
  }

  // ===================================================================== wyszukiwanie
  function podswietl(ids) {
    const zbior = ids ? new Set(ids) : null;
    rejestr.forEach((w) => {
      if (w.def.typ !== 'urzadzenie') return;
      w.g.classList.toggle('trafienie', !!zbior && zbior.has(w.def.id));
    });
  }

  function upewnijWidocznosc(def) {
    let zmiana = false;
    if (!def.warstwy.some((id) => stan.warstwy.has(id))) { stan.warstwy.add(def.warstwy[0]); zmiana = true; }
    if (def.status && !stan.statusy.has(def.status)) { stan.statusy.add(def.status); zmiana = true; }
    if (zmiana) { stan.widok = null; zastosuj(); }
  }

  function przejdzDo(id) {
    const def = ELEMENTY.get(id);
    if (!def) return;
    upewnijWidocznosc(def);
    if (def.xy) {
      const w = Math.min(stan.v.w, 520);
      animuj({ x: def.xy[0] - w / 2, y: def.xy[1] - (stan.v.h * w / stan.v.w) / 2, w, h: stan.v.h * w / stan.v.w });
    }
    if (def.typ === 'urzadzenie') wybierz(id); else pokazInfo(def);
  }

  function szukaj() {
    const q = normalizuj(poleSzukaj.value.trim());
    wyczysc(wyniki);
    if (!q) { podswietl(null); return; }
    const trafienia = D.elementy.filter((d) => normalizuj([d.nazwa, d.model, d.opis, d.uwagi, d.tekst,
      d.etykieta && d.etykieta.tekst, d.id].join(' ')).indexOf(q) >= 0);
    const pokoje = D.pomieszczenia.filter((p) => normalizuj(p.nazwa + ' ' + (p.opis || '')).indexOf(q) >= 0);
    if (!trafienia.length && !pokoje.length) {
      h('div', { class: 'brak-wynikow' }, wyniki, 'Brak wyników.');
      podswietl(null);
      return;
    }
    pokoje.slice(0, 4).forEach((p) => {
      const b = h('button', { type: 'button', class: 'wynik', role: 'option' }, wyniki);
      h('span', null, b, p.nazwa);
      h('small', null, b, 'pomieszczenie');
      b.addEventListener('click', () => pokazPokoj(p));
    });
    trafienia.slice(0, 14).forEach((d) => {
      const b = h('button', { type: 'button', class: 'wynik', role: 'option' }, wyniki);
      h('span', { class: 'probka', style: 'background:' + kolorWarstwy(d.warstwy[0]) }, b);
      h('span', null, b, d.nazwa || d.tekst);
      const pk = pokojDla(d);
      h('small', null, b, pk ? pk.nazwa : (d.xy ? 'poza mieszkaniem' : ''));
      b.addEventListener('click', () => przejdzDo(d.id));
      b.addEventListener('mouseenter', () => podswietl([d.id]));
      b.addEventListener('mouseleave', () => podswietl(trafienia.map((t) => t.id)));
    });
    podswietl(trafienia.map((t) => t.id));
  }

  // ===================================================================== zoom i przesuwanie
  function ustawV(v) {
    stan.v = v;
    svg.setAttribute('viewBox', `${v.x.toFixed(2)} ${v.y.toFixed(2)} ${v.w.toFixed(2)} ${v.h.toFixed(2)}`);
  }

  function punktSVG(cx, cy) {
    const p = svg.createSVGPoint();
    p.x = cx;
    p.y = cy;
    return p.matrixTransform(svg.getScreenCTM().inverse());
  }

  function zoom(f, cx, cy) {
    const v = stan.v;
    const w = ogranicz(v.w * f, MIN_W, MAX_W);
    const k = w / v.w;
    ustawV({ x: cx - (cx - v.x) * k, y: cy - (cy - v.y) * k, w, h: v.h * k });
  }

  function zoomSrodek(f) {
    const v = stan.v;
    const cel = { w: ogranicz(v.w * f, MIN_W, MAX_W) };
    cel.h = v.h * cel.w / v.w;
    cel.x = v.x + (v.w - cel.w) / 2;
    cel.y = v.y + (v.h - cel.h) / 2;
    animuj(cel, 180);
  }

  let animacja = null;
  function animuj(cel, ms) {
    const start = Object.assign({}, stan.v), t0 = performance.now(), czas = ms || 320;
    if (animacja) cancelAnimationFrame(animacja);
    function krok(t) {
      const u = Math.min(1, (t - t0) / czas);
      const e = u < 0.5 ? 2 * u * u : 1 - Math.pow(-2 * u + 2, 2) / 2;
      ustawV({ x: start.x + (cel.x - start.x) * e, y: start.y + (cel.y - start.y) * e,
        w: start.w + (cel.w - start.w) * e, h: start.h + (cel.h - start.h) * e });
      animacja = u < 1 ? requestAnimationFrame(krok) : null;
    }
    animacja = requestAnimationFrame(krok);
  }

  const wskazniki = new Map();
  let przeciaganie = null, szczypanie = null, przesuniete = false;

  function zablokujKlik() { return przesuniete; }

  svg.addEventListener('wheel', (e) => {
    e.preventDefault();
    const p = punktSVG(e.clientX, e.clientY);
    const delta = e.deltaMode === 1 ? e.deltaY * 33 : e.deltaY;
    zoom(Math.pow(1.0016, delta), p.x, p.y);
  }, { passive: false });

  function srodekISkala() {
    const [a, b] = Array.from(wskazniki.values());
    return { d: Math.hypot(a.x - b.x, a.y - b.y) || 1, cx: (a.x + b.x) / 2, cy: (a.y + b.y) / 2 };
  }

  svg.addEventListener('pointerdown', (e) => {
    if (e.pointerType === 'mouse' && e.button !== 0) return;
    wskazniki.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (wskazniki.size === 1) {
      przeciaganie = { x: e.clientX, y: e.clientY, v: Object.assign({}, stan.v) };
      szczypanie = null;
      przesuniete = false;
    } else if (wskazniki.size === 2) {
      przeciaganie = null;
      szczypanie = { start: srodekISkala(), v: Object.assign({}, stan.v) };
      przesuniete = true;
    }
  });

  svg.addEventListener('pointermove', (e) => {
    if (trybLinijki()) ruchLinijki(e);
    if (!wskazniki.has(e.pointerId)) return;
    wskazniki.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (wskazniki.size === 2 && szczypanie) {
      const s0 = szczypanie, teraz = srodekISkala();
      ustawV(Object.assign({}, s0.v));
      const p = punktSVG(s0.start.cx, s0.start.cy);
      zoom(s0.start.d / teraz.d, p.x, p.y);
      const k = svg.getScreenCTM().a;
      ustawV(Object.assign({}, stan.v, { x: stan.v.x - (teraz.cx - s0.start.cx) / k, y: stan.v.y - (teraz.cy - s0.start.cy) / k }));
      return;
    }
    if (!przeciaganie) return;
    const dx = e.clientX - przeciaganie.x, dy = e.clientY - przeciaganie.y;
    if (!przesuniete && Math.hypot(dx, dy) < 4) return;
    if (!przesuniete) {
      przesuniete = true;
      try { svg.setPointerCapture(e.pointerId); } catch (err) { /* brak przechwycenia */ }
      svg.classList.add('przesuwanie');
      ukryjDymek();
    }
    const k = svg.getScreenCTM().a;
    ustawV(Object.assign({}, przeciaganie.v, { x: przeciaganie.v.x - dx / k, y: przeciaganie.v.y - dy / k }));
  });

  function koniecWskaznika(e) {
    wskazniki.delete(e.pointerId);
    if (wskazniki.size < 2) szczypanie = null;
    if (wskazniki.size === 0) {
      przeciaganie = null;
      svg.classList.remove('przesuwanie');
    }
  }
  svg.addEventListener('pointerup', koniecWskaznika);
  svg.addEventListener('pointercancel', koniecWskaznika);
  svg.addEventListener('pointerleave', (e) => { if (e.pointerType === 'mouse' && !przesuniete) ukryjDymek(); });

  svg.addEventListener('dblclick', (e) => {
    if (trybLinijki()) return;
    const p = punktSVG(e.clientX, e.clientY);
    const v = stan.v, w = ogranicz(v.w * 0.55, MIN_W, MAX_W), k = w / v.w;
    animuj({ x: p.x - (p.x - v.x) * k, y: p.y - (p.y - v.y) * k, w, h: v.h * k }, 220);
  });

  svg.addEventListener('click', (e) => {
    if (przesuniete || trybLinijki()) return;
    if (e.target === svg) zamknijKarte();
  });

  // ===================================================================== linijka
  const linijka = { aktywna: false, a: null, b: null };
  const przyciskLinijki = document.getElementById('przycisk-linijka');

  function trybLinijki() { return linijka.aktywna; }

  function przelaczLinijke(wlacz) {
    linijka.aktywna = wlacz === undefined ? !linijka.aktywna : wlacz;
    przyciskLinijki.classList.toggle('aktywny', linijka.aktywna);
    svg.classList.toggle('tryb-linijki', linijka.aktywna);
    linijka.a = null;
    linijka.b = null;
    wyczysc(G.linijka);
    ukryjDymek();
    pomiarBox.hidden = !linijka.aktywna;
    pomiarBox.textContent = 'Kliknij punkt początkowy (Shift — poziomo lub pionowo)';
  }

  function przyciagnij(a, p, shift) {
    if (!shift || !a) return p;
    return Math.abs(p[0] - a[0]) > Math.abs(p[1] - a[1]) ? [p[0], a[1]] : [a[0], p[1]];
  }

  function rysujPomiar(b) {
    wyczysc(G.linijka);
    const a = linijka.a;
    if (!a) return;
    const k = '#d62828';
    el('circle', { cx: a[0], cy: a[1], r: 2.6, fill: k }, G.linijka);
    if (!b) return;
    el('line', { x1: a[0], y1: a[1], x2: b[0], y2: b[1], stroke: k, 'stroke-width': 1.6, 'stroke-dasharray': '5 3' }, G.linijka);
    el('circle', { cx: b[0], cy: b[1], r: 2.6, fill: k }, G.linijka);
    const m = Math.hypot(b[0] - a[0], b[1] - a[1]) * S;
    tekst({ x: (a[0] + b[0]) / 2, y: (a[1] + b[1]) / 2 - 9, t: liczba(m, 2) + ' m', size: 10, bold: true, color: k }, G.linijka);
    pomiarBox.textContent = `Odległość: ${liczba(m, 2)} m (${Math.round(m * 100)} cm)` +
      (linijka.b ? ' · kliknij, żeby zmierzyć od nowa' : '');
  }

  function ruchLinijki(e) {
    if (!linijka.a || linijka.b) return;
    const p = punktSVG(e.clientX, e.clientY);
    rysujPomiar(przyciagnij(linijka.a, [p.x, p.y], e.shiftKey));
  }

  svg.addEventListener('click', (e) => {
    if (!trybLinijki() || przesuniete) return;
    e.stopPropagation();
    e.preventDefault();
    const p = punktSVG(e.clientX, e.clientY);
    if (!linijka.a || linijka.b) {
      linijka.a = [p.x, p.y];
      linijka.b = null;
      rysujPomiar(null);
      pomiarBox.textContent = 'Kliknij punkt końcowy';
    } else {
      linijka.b = przyciagnij(linijka.a, [p.x, p.y], e.shiftKey);
      rysujPomiar(linijka.b);
    }
  }, true);

  // ===================================================================== eksport i druk
  function nazwyAktywnychWarstw() {
    return D.warstwy.filter((w) => stan.warstwy.has(w.id) && w.id !== 'meble' && w.id !== 'opisy').map((w) => w.nazwa);
  }

  function przygotujSvg(szerPx) {
    const aktywne = aktywneLegendy();
    // wzory z legendy muszą istnieć w <defs>, zanim powstanie kopia
    aktywne.forEach((w) => w.legenda.forEach((it) => {
      if (it.wzor === 'kreski') wzorKreski(it.kolor);
      if (it.wzor === 'krata') wzorKrata(it.kolor);
      if (it.wzor === 'obszar') wzorRury(it.kolor);
      if (it.wzor === 'wymiar') grotWymiaru(it.kolor);
    }));
    const kopia = svg.cloneNode(true);
    kopia.setAttribute('xmlns', NS);
    kopia.removeAttribute('class');
    kopia.querySelectorAll('[display="none"]').forEach((n) => n.remove());
    const pokoje = kopia.querySelector('#g-pokoje');
    if (pokoje) pokoje.remove();
    kopia.querySelectorAll('.pierscien').forEach((n) => n.remove());
    if (!stan.etykiety) kopia.querySelectorAll('.etykieta').forEach((n) => n.remove());

    // tytuł nad planem i legenda pod planem
    const nazwy = nazwyAktywnychWarstw();
    const linieTytulu = [];
    for (let i = 0; i < nazwy.length; i += 4) linieTytulu.push(nazwy.slice(i, i + 4).join(' · '));
    const gora = 24 + linieTytulu.length * 12;
    const wiersze = [];
    aktywne.forEach((w) => {
      wiersze.push({ naglowek: w.nazwa });
      w.legenda.forEach((it) => wiersze.push(it));
    });
    if (aktywne.length) {
      wiersze.push({ naglowek: 'Status i położenie' });
      LEGENDA_STATUSU.forEach((it) => wiersze.push(it));
    }
    const kolumny = 4, naKolumne = Math.ceil(wiersze.length / kolumny), krok = 14;
    const dol = wiersze.length ? naKolumne * krok + 18 : 0;
    const vb = { x: PELNY.x, y: PELNY.y - gora, w: PELNY.w, h: PELNY.h + gora + dol };
    const wysPx = Math.round(szerPx * vb.h / vb.w);
    kopia.setAttribute('viewBox', `${vb.x} ${vb.y} ${vb.w} ${vb.h}`);
    kopia.setAttribute('width', szerPx);
    kopia.setAttribute('height', wysPx);

    const tlo = el('rect', { x: vb.x, y: vb.y, width: vb.w, height: vb.h, fill: '#fff' });
    kopia.insertBefore(tlo, kopia.firstChild.nextSibling);
    const naglowek = el('g', null, kopia);
    tekst({ x: vb.x + 10, y: vb.y + 13, t: 'Plan mieszkania', size: 13, bold: true, color: '#2f2f2f', anchor: 'start', halo: false }, naglowek);
    linieTytulu.forEach((ln, i) => {
      tekst({ x: vb.x + 10, y: vb.y + 28 + i * 12, t: (i === 0 ? 'Warstwy: ' : '') + ln, size: 9, color: '#5b6570', anchor: 'start', halo: false }, naglowek);
    });
    tekst({ x: vb.x + vb.w - 10, y: vb.y + 13, t: D.meta.aktualizacja, size: 8, color: '#8a939c', anchor: 'end', halo: false }, naglowek);

    if (wiersze.length) {
      const legenda = el('g', null, kopia);
      const y0 = PELNY.y + PELNY.h + 10, szerKol = (vb.w - 20) / kolumny;
      wiersze.forEach((wiersz, i) => {
        const x = vb.x + 10 + Math.floor(i / naKolumne) * szerKol;
        const y = y0 + (i % naKolumne) * krok + 6;
        if (wiersz.naglowek) {
          tekst({ x, y, t: wiersz.naglowek, size: 8.6, bold: true, color: '#2f2f2f', anchor: 'start', halo: false }, legenda);
        } else {
          rysujProbke(Object.assign({}, wiersz, { rozmiar: 9 }), legenda, x + 9, y);
          tekst({ x: x + 23, y, t: wiersz.tekst, size: 8.2, color: '#3a3f45', anchor: 'start', halo: false }, legenda);
        }
      });
    }
    return { tresc: new XMLSerializer().serializeToString(kopia), szer: szerPx, wys: wysPx };
  }

  function pobierz(nazwa, blob) {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = nazwa;
    document.body.appendChild(a);
    a.click();
    setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1500);
  }

  function eksportSvg() {
    const wynik = przygotujSvg(Math.round(PELNY.w * 1.6));
    pobierz('plan-mieszkania.svg', new Blob([wynik.tresc], { type: 'image/svg+xml;charset=utf-8' }));
  }

  function eksportPng() {
    const wynik = przygotujSvg(2600);
    const img = new Image();
    img.onload = () => {
      const c = document.createElement('canvas');
      c.width = wynik.szer;
      c.height = wynik.wys;
      const ctx = c.getContext('2d');
      ctx.fillStyle = '#fff';
      ctx.fillRect(0, 0, c.width, c.height);
      ctx.drawImage(img, 0, 0, c.width, c.height);
      c.toBlob((b) => { if (b) pobierz('plan-mieszkania.png', b); }, 'image/png');
    };
    img.onerror = () => alert('Nie udało się utworzyć obrazu PNG — spróbuj eksportu SVG.');
    img.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(wynik.tresc);
  }

  // ===================================================================== adres (hash)
  function zapiszAdres() {
    let hash;
    if (stan.widok) hash = '#widok=' + stan.widok;
    else {
      hash = '#w=' + D.warstwy.filter((w) => stan.warstwy.has(w.id)).map((w) => w.id).join(',');
      const s = STATUSY.filter((x) => stan.statusy.has(x));
      if (s.length !== STATUSY.length) hash += '&s=' + s.join(',');
    }
    if (stan.wybrany) hash += '&u=' + encodeURIComponent(stan.wybrany);
    if (location.hash === hash) return;
    try { history.replaceState(null, '', hash); } catch (err) { /* np. ograniczenia file:// */ }
  }

  function wczytajAdres() {
    const p = new URLSearchParams(location.hash.replace(/^#/, ''));
    stan.doWybrania = p.get('u') && ELEMENTY.has(p.get('u')) ? p.get('u') : null;
    if (p.get('widok') && D.widoki.some((v) => v.id === p.get('widok'))) {
      ustawWidok(p.get('widok'), true);
      return true;
    }
    if (p.has('w')) {
      stan.warstwy = new Set(p.get('w').split(',').filter((id) => WARSTWY.has(id)));
      stan.statusy = p.has('s') ? new Set(p.get('s').split(',').filter((s) => STATUSY.indexOf(s) >= 0)) : new Set(STATUSY);
      stan.widok = null;
      return true;
    }
    return false;
  }

  // ===================================================================== przyciski i klawiatura
  function podepnijNarzedzia() {
    document.getElementById('zoom-plus').addEventListener('click', () => zoomSrodek(0.75));
    document.getElementById('zoom-minus').addEventListener('click', () => zoomSrodek(1.33));
    document.getElementById('zoom-dopasuj').addEventListener('click', () => animuj(PELNY));
    przyciskLinijki.addEventListener('click', () => przelaczLinijke());
    document.getElementById('eksport-svg').addEventListener('click', eksportSvg);
    document.getElementById('eksport-png').addEventListener('click', eksportPng);
    document.getElementById('drukuj').addEventListener('click', () => { animuj(PELNY, 1); setTimeout(() => window.print(), 60); });
    document.getElementById('przelacz-panel').addEventListener('click', () => document.body.classList.toggle('panel-ukryty'));
    poleSzukaj.addEventListener('input', szukaj);
    poleSzukaj.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        const pierwszy = wyniki.querySelector('.wynik');
        if (pierwszy) pierwszy.click();
      }
    });

    document.addEventListener('keydown', (e) => {
      const cel = e.target;
      if (cel && (cel.tagName === 'INPUT' || cel.tagName === 'TEXTAREA')) {
        if (e.key === 'Escape') cel.blur();
        return;
      }
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key === '/') { e.preventDefault(); poleSzukaj.focus(); poleSzukaj.select(); }
      else if (e.key === '+' || e.key === '=') zoomSrodek(0.75);
      else if (e.key === '-' || e.key === '_') zoomSrodek(1.33);
      else if (e.key === 'f' || e.key === 'F') animuj(PELNY);
      else if (e.key === 'r' || e.key === 'R') przelaczLinijke();
      else if (e.key === 'Escape') {
        if (linijka.aktywna) przelaczLinijke(false);
        else zamknijKarte();
      }
    });

    if (window.matchMedia('(max-width: 900px)').matches) document.body.classList.add('panel-ukryty');
  }

  // ===================================================================== start
  rysujPodklad();
  D.meble.forEach((pr) => rysuj(pr, G.meble));
  rysujPokoje();
  rysujOpisy();
  rysujElementy();
  zbudujPanel();
  podepnijNarzedzia();
  if (!wczytajAdres()) ustawWidok(D.domyslnyWidok, true);
  ustawV(Object.assign({}, PELNY));
  zastosuj();
  if (stan.doWybrania) przejdzDo(stan.doWybrania);
  window.addEventListener('hashchange', () => {
    if (!wczytajAdres()) return;
    zastosuj();
    if (stan.doWybrania && stan.doWybrania !== stan.wybrany) przejdzDo(stan.doWybrania);
  });
})();
