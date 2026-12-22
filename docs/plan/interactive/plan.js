/* Interactive apartment plan — Alfred.
 * No dependencies and no server: just open index.html in a browser (also from a file).
 * Geometry, layers and devices: data.js.
 */
(function () {
  'use strict';

  const D = window.PLAN_DATA;
  if (!D) {
    document.getElementById('plan-area').textContent = 'Nie udało się wczytać danych planu (data.js).';
    return;
  }

  const NS = 'http://www.w3.org/2000/svg';
  const S = D.meta.scale;                 // metres per plan pixel
  const C = D.colors;
  const FONT = 'system-ui, -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif';
  const STATUSES = ['existing', 'planned', 'proposed'];
  const STATUS_NAME = { existing: 'istnieje', planned: 'planowane', proposed: 'propozycja' };
  // statuses in the page address keep their Polish names, so saved links (#…&s=…) stay valid
  const STATUS_URL = { existing: 'istnieje', planned: 'planowane', proposed: 'propozycja' };
  // ids of the base layers (data ids: they appear in the page address)
  const FURNITURE_LAYER = 'meble', ANNOTATIONS_LAYER = 'opisy';
  const MIN_W = 70, MAX_W = 2600;

  const svg = document.getElementById('plan');
  const tooltip = document.getElementById('tooltip');
  const card = document.getElementById('details');
  const measureBox = document.getElementById('measurement');
  const searchField = document.getElementById('search');
  const results = document.getElementById('results');

  const FULL = { x: D.viewBox[0], y: D.viewBox[1], w: D.viewBox[2], h: D.viewBox[3] };
  const LAYERS = new Map(D.layers.map((l) => [l.id, l]));
  const ROOMS = new Map(D.rooms.map((r) => [r.id, r]));
  const ELEMENTS = new Map(D.elements.map((e) => [e.id, e]));

  const state = {
    layers: new Set(),
    statuses: new Set(STATUSES),
    ranges: true,
    labels: true,
    furnitureOpacity: 0.55,
    view: null,
    v: Object.assign({}, FULL),
    selected: null,
    room: null
  };

  // ===================================================================== helpers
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

  function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); }
  function pts(list) { return list.map((p) => p[0] + ',' + p[1]).join(' '); }
  function clamp(v, a, b) { return Math.max(a, Math.min(b, v)); }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => (
      { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }
  function formatNumber(n, places) { return n.toFixed(places === undefined ? 2 : places).replace('.', ','); }
  // lower case without Polish diacritics, so that e.g. "lazienka" finds "Łazienka"
  function foldText(s) {
    return String(s || '').toLowerCase().replace(/ł/g, 'l').normalize('NFD').replace(/[\u0300-\u036f]/g, '');
  }

  function inPolygon(x, y, poly) {
    let inside = false;
    for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
      const xi = poly[i][0], yi = poly[i][1], xj = poly[j][0], yj = poly[j][1];
      if (((yi > y) !== (yj > y)) && (x < (xj - xi) * (y - yi) / (yj - yi) + xi)) inside = !inside;
    }
    return inside;
  }

  function roomOf(def) {
    if (def.room) return ROOMS.get(def.room) || null;
    if (!def.xy) return null;
    return D.rooms.find((r) => inPolygon(def.xy[0], def.xy[1], r.poly)) || null;
  }

  function layerColor(id) { const l = LAYERS.get(id); return l ? l.color : '#888'; }

  // ===================================================================== SVG definitions
  const defs = el('defs', null, svg);

  function colorId(c) { return c.replace(/[^0-9a-z]/gi, ''); }

  function hatchPattern(color) {
    const id = 'hatch-' + colorId(color);
    if (!document.getElementById(id)) {
      const p = el('pattern', { id, width: 6, height: 6, patternUnits: 'userSpaceOnUse', patternTransform: 'rotate(45)' }, defs);
      el('line', { x1: 0, y1: 0, x2: 0, y2: 6, stroke: color, 'stroke-width': 1.4, 'stroke-opacity': 0.8 }, p);
    }
    return 'url(#' + id + ')';
  }

  function crosshatchPattern(color) {
    const id = 'crosshatch-' + colorId(color);
    if (!document.getElementById(id)) {
      const p = el('pattern', { id, width: 7, height: 7, patternUnits: 'userSpaceOnUse', patternTransform: 'rotate(45)' }, defs);
      el('path', { d: 'M 0 0 V 7 M 0 0 H 7', stroke: color, 'stroke-width': 1, 'stroke-opacity': 0.75, fill: 'none' }, p);
    }
    return 'url(#' + id + ')';
  }

  function arrowhead(color) {
    const id = 'arrowhead-' + colorId(color);
    if (!document.getElementById(id)) {
      const m = el('marker', { id, viewBox: '0 0 10 10', refX: 9, refY: 5, markerWidth: 6, markerHeight: 6,
        orient: 'auto-start-reverse', markerUnits: 'strokeWidth' }, defs);
      el('path', { d: 'M 0 0 L 10 5 L 0 10 z', fill: color }, m);
    }
    return 'url(#' + id + ')';
  }

  // slim arrowhead of a dimension line (as in the PDF plan)
  function dimensionArrowhead(color) {
    const id = 'dim-arrowhead-' + colorId(color);
    if (!document.getElementById(id)) {
      const m = el('marker', { id, viewBox: '0 0 10 10', refX: 10, refY: 5, markerWidth: 7, markerHeight: 7,
        orient: 'auto-start-reverse', markerUnits: 'strokeWidth' }, defs);
      el('path', { d: 'M 0 1.8 L 10 5 L 0 8.2 z', fill: color }, m);
    }
    return 'url(#' + id + ')';
  }

  // floor heating pipes: horizontal lines approx. every 10 cm
  function pipePattern(color) {
    const id = 'pipes-' + colorId(color);
    if (!document.getElementById(id)) {
      const p = el('pattern', { id, width: 8, height: 5.8, patternUnits: 'userSpaceOnUse' }, defs);
      el('line', { x1: 0, y1: 2.9, x2: 8, y2: 2.9, stroke: color, 'stroke-width': 0.9, 'stroke-opacity': 0.5 }, p);
    }
    return 'url(#' + id + ')';
  }

  (function floors() {
    const t = 0.3 / S;                         // 30 × 30 cm tiles
    const p = el('pattern', { id: 'tile-pattern', width: t, height: t, patternUnits: 'userSpaceOnUse', x: 712, y: 222 }, defs);
    el('rect', { width: t, height: t, fill: C.floorBathroom }, p);
    el('path', { d: `M ${t} 0 V ${t} M 0 ${t} H ${t}`, stroke: '#cad7df', 'stroke-width': 0.6, fill: 'none' }, p);
    const d = 0.12 / S;                        // boards every 12 cm
    const q = el('pattern', { id: 'board-pattern', width: d, height: 10, patternUnits: 'userSpaceOnUse', x: 848, y: 600 }, defs);
    el('rect', { width: d, height: 10, fill: C.floorBalcony }, q);
    el('line', { x1: d, y1: 0, x2: d, y2: 10, stroke: '#d6d6d6', 'stroke-width': 0.7 }, q);
    D.rooms.forEach((room) => {
      const c = el('clipPath', { id: 'clip-' + room.id }, defs);
      el('polygon', { points: pts(room.poly) }, c);
    });
  })();

  const G = {};
  ['base', 'furniture', 'rooms', 'areas', 'ranges', 'zones', 'annotations', 'lines', 'devices', 'ruler'].forEach((n) => {
    G[n] = el('g', { id: 'g-' + n }, svg);
  });

  // ===================================================================== primitives
  function drawText(pr, parent, cls) {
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
      class: cls
    }, parent);
    const lines = String(pr.t).split('\n');
    if (lines.length === 1) {
      t.textContent = lines[0];
    } else {
      lines.forEach((ln, i) => {
        el('tspan', { x: pr.x, dy: i === 0 ? (-(lines.length - 1) * 0.6) + 'em' : '1.2em' }, t).textContent = ln;
      });
    }
    return t;
  }

  function drawRect(pr, parent) {
    return el('rect', {
      x: Math.min(pr.x1, pr.x2), y: Math.min(pr.y1, pr.y2),
      width: Math.abs(pr.x2 - pr.x1), height: Math.abs(pr.y2 - pr.y1),
      rx: pr.rx, fill: pr.fill || 'none', stroke: pr.stroke || 'none',
      'stroke-width': pr.sw, 'stroke-dasharray': pr.dash
    }, parent);
  }

  function drawPrimitive(pr, parent) {
    switch (pr.p) {
      case 'rect': return drawRect(pr, parent);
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
      case 'arrow': {
        const k = pr.stroke || '#555';
        return el('line', { x1: pr.x1, y1: pr.y1, x2: pr.x2, y2: pr.y2, stroke: k, 'stroke-width': pr.sw || 1,
          'marker-end': arrowhead(k) }, parent);
      }
      case 'text': return drawText(pr, parent);
      case 'wardrobe': {
        const g = el('g', null, parent);
        drawRect({ x1: pr.x1, y1: pr.y1, x2: pr.x2, y2: pr.y2, fill: C.wardrobe, stroke: C.woodEdge, sw: 0.9 }, g);
        el('line', { x1: pr.x1, y1: pr.y1, x2: pr.x2, y2: pr.y2, stroke: C.wardrobeLine, 'stroke-width': 0.7 }, g);
        el('line', { x1: pr.x1, y1: pr.y2, x2: pr.x2, y2: pr.y1, stroke: C.wardrobeLine, 'stroke-width': 0.7 }, g);
        const tall = (pr.y2 - pr.y1) > 1.5 * (pr.x2 - pr.x1);
        drawText({ x: (pr.x1 + pr.x2) / 2, y: (pr.y1 + pr.y2) / 2, t: pr.t || 'szafa', size: 7.2, rot: tall ? -90 : 0 }, g);
        return g;
      }
      case 'chair': {
        const s = pr.s || 8;
        return el('rect', { x: pr.cx - s, y: pr.cy - s, width: 2 * s, height: 2 * s, rx: 2.9,
          fill: '#b39069', stroke: '#7a5c3a', 'stroke-width': 0.7 }, parent);
      }
      case 'group': {
        const g = el('g', { transform: `rotate(${pr.rot} ${pr.cx} ${pr.cy})` }, parent);
        pr.items.forEach((i) => drawPrimitive(i, g));
        return g;
      }
      case 'dimension': {
        const g = el('g', null, parent);
        const k = '#6b6b6b';
        el('line', { x1: pr.x1, y1: pr.y1, x2: pr.x2, y2: pr.y2, stroke: k, 'stroke-width': 0.9,
          'marker-start': arrowhead(k), 'marker-end': arrowhead(k) }, g);
        drawText({ x: (pr.x1 + pr.x2) / 2, y: pr.y1 - 7, t: pr.t, size: 7.2, color: k }, g);
        return g;
      }
      case 'scalebar': {
        const g = el('g', null, parent);
        const seg = 0.5 / S, height = 0.08 / S;
        for (let i = 0; i < 4; i++) {
          el('rect', { x: pr.x + i * seg, y: pr.y - height, width: seg, height,
            fill: i % 2 ? '#fff' : '#111', stroke: '#111', 'stroke-width': 0.8 }, g);
        }
        ['0', '0,5', '1', '1,5', '2 m'].forEach((t, i) => {
          drawText({ x: pr.x + i * seg, y: pr.y + 9, t, size: 8.2, color: '#222', halo: false }, g);
        });
        return g;
      }
      default:
        return null;
    }
  }

  // ===================================================================== device symbols
  function regularPolygon(x, y, r, n, start) {
    const out = [];
    for (let i = 0; i < n; i++) {
      const a = (start + i * 360 / n) * Math.PI / 180;
      out.push([x + r * Math.cos(a), y + r * Math.sin(a)]);
    }
    return out;
  }

  function star(x, y, R, r) {
    const out = [];
    for (let i = 0; i < 10; i++) {
      const a = (-90 + i * 36) * Math.PI / 180;
      const rr = i % 2 ? r : R;
      out.push([x + rr * Math.cos(a), y + rr * Math.sin(a)]);
    }
    return out;
  }

  function cross(x, y, a) {
    const t = a * 0.36;
    const p = [[-a, -a + t], [-a + t, -a], [0, -t], [a - t, -a], [a, -a + t], [t, 0],
      [a, a - t], [a - t, a], [0, t], [-a + t, a], [-a, a - t], [-t, 0]];
    return 'M ' + p.map((q) => (x + q[0]).toFixed(2) + ' ' + (y + q[1]).toFixed(2)).join(' L ') + ' Z';
  }

  function direction(def, fallback) { return typeof def.direction === 'number' ? def.direction : (fallback || 0); }

  // icon points in the local frame (unit = size, icon pointing right)
  function localPoints(x, y, s, list) { return pts(list.map((p) => [(x + p[0] * s).toFixed(2), (y + p[1] * s).toFixed(2)])); }

  function drawSymbol(def, parent) {
    const x = def.xy[0], y = def.xy[1];
    const s = def.size || 9, r = s / 2;
    const fill = def.color || '#888';
    const outline = def.outline || '#1a1a1a';
    const white = outline === '#fff' || outline === 'white';
    const a = { fill, stroke: outline, 'stroke-width': white ? 1.4 : 0.9, 'stroke-linejoin': 'round', class: 'shape' };

    if (def.status === 'planned' || def.status === 'proposed') {
      el('circle', { cx: x, cy: y, r: r + 3.4, fill: 'none', stroke: white ? fill : outline, 'stroke-width': 1.1,
        'stroke-dasharray': def.status === 'planned' ? '3.2 2' : '1.1 1.9', 'stroke-linecap': 'round' }, parent);
    }

    switch (def.symbol) {
      case 'square':
        el('rect', Object.assign({ x: x - r, y: y - r, width: s, height: s, rx: s * 0.12 }, a), parent); break;
      case 'diamond':
        el('polygon', Object.assign({ points: pts([[x, y - r * 1.25], [x + r * 1.25, y], [x, y + r * 1.25], [x - r * 1.25, y]]) }, a), parent); break;
      case 'triangle':
        el('polygon', Object.assign({ points: pts([[x - r * 1.1, y - r * 0.8], [x + r * 1.1, y - r * 0.8], [x, y + r * 1.1]]) }, a), parent); break;
      case 'pentagon':
        el('polygon', Object.assign({ points: pts(regularPolygon(x, y, r * 1.12, 5, -90)) }, a), parent); break;
      case 'hexagon':
        el('polygon', Object.assign({ points: pts(regularPolygon(x, y, r * 1.12, 6, -90)) }, a), parent); break;
      case 'star':
        el('polygon', Object.assign({ points: pts(star(x, y, r * 1.15, r * 0.5)) }, a), parent); break;
      case 'x':
        el('path', Object.assign({ d: cross(x, y, r) }, a), parent); break;
      case 'letter':
        el('circle', Object.assign({ cx: x, cy: y, r }, a), parent);
        drawText({ x, y: y + 0.4, t: def.letter || '?', size: s * 0.62, bold: true, color: outline, halo: false }, parent);
        break;
      case 'rack': {
        const g = el('g', { class: 'shape' }, parent);
        el('rect', { x: x - r, y: y - r * 1.3, width: s, height: s * 1.3, rx: 1.5, fill, stroke: '#263238', 'stroke-width': 0.9 }, g);
        for (let i = 1; i <= 3; i++) {
          const yy = y - r * 1.3 + i * s * 1.3 / 4;
          el('line', { x1: x - r + 2, y1: yy, x2: x + r - 2, y2: yy, stroke: '#cfd8dc', 'stroke-width': 0.9 }, g);
        }
        break;
      }
      case 'camera': {
        // body and lens pointing along the "direction" field (0° = right, 90° = up the drawing)
        const g = el('g', { class: 'shape', transform: `rotate(${-direction(def)} ${x} ${y})` }, parent);
        el('polygon', { points: localPoints(x, y, s, [[-0.5, -0.32], [0.18, -0.32], [0.18, 0.32], [-0.5, 0.32]]), fill,
          stroke: outline, 'stroke-width': 0.9, 'stroke-linejoin': 'round' }, g);
        el('polygon', { points: localPoints(x, y, s, [[0.18, -0.18], [0.55, -0.34], [0.55, 0.34], [0.18, 0.18]]), fill: outline,
          stroke: outline, 'stroke-width': 0.9, 'stroke-linejoin': 'round' }, g);
        break;
      }
      case 'pir': {
        // PIR detector: base at the wall and a dome with the lens pointing at the guarded area
        const g = el('g', { class: 'shape', transform: `rotate(${-direction(def)} ${x} ${y})` }, parent);
        const bx = x - 0.2 * s, R = 0.5 * s, r2 = 0.27 * s;
        el('rect', { x: x - 0.45 * s, y: y - R, width: 0.25 * s, height: s, fill: outline, stroke: outline, 'stroke-width': 0.6 }, g);
        el('path', { d: `M ${bx} ${y - R} A ${R} ${R} 0 0 1 ${bx} ${y + R} Z`, fill, stroke: outline, 'stroke-width': 0.9,
          'stroke-linejoin': 'round' }, g);
        el('path', { d: `M ${bx} ${y - r2} A ${r2} ${r2} 0 0 1 ${bx} ${y + r2}`, fill: 'none', stroke: outline, 'stroke-width': 0.6 }, g);
        break;
      }
      case 'downlight':
        el('circle', { cx: x, cy: y, r, fill: def.color || '#ffe14d', stroke: def.outline || '#8a6d00', 'stroke-width': 0.7,
          class: 'shape' }, parent);
        el('circle', { cx: x, cy: y, r: r * 0.38, fill: '#fffbe0' }, parent);
        break;
      case 'pendant': {
        // pendant lamp: light point symbol (circle with a cross)
        const k = def.outline || '#d62828', d = r * 0.62;
        const g = el('g', { class: 'shape' }, parent);
        el('circle', { cx: x, cy: y, r, fill: '#fff', stroke: k, 'stroke-width': 1.2 }, g);
        el('path', { d: `M ${x - d} ${y - d} L ${x + d} ${y + d} M ${x - d} ${y + d} L ${x + d} ${y - d}`, stroke: k,
          'stroke-width': 1.1 }, g);
        break;
      }
      case 'sconce': {
        // wall lamp: half circle with the flat side at the wall, bulging into the room (up by default)
        const g = el('g', { class: 'shape', transform: `rotate(${-direction(def, 90)} ${x} ${y})` }, parent);
        el('path', { d: `M ${x} ${y - r} A ${r} ${r} 0 0 1 ${x} ${y + r} Z`, fill, stroke: outline, 'stroke-width': 0.9 }, g);
        break;
      }
      default:
        el('circle', Object.assign({ cx: x, cy: y, r }, a), parent);
    }

    if (def.approximate) approximateBadge(x + r * 0.95 + 2.2, y - r * 0.95 - 2.2, parent);
  }

  function approximateBadge(bx, by, parent) {
    el('circle', { cx: bx, cy: by, r: 3.1, fill: '#fff', stroke: '#7e57c2', 'stroke-width': 0.8 }, parent);
    drawText({ x: bx, y: by + 0.2, t: '?', size: 4.6, bold: true, color: '#5b3a9e', halo: false }, parent);
  }

  // ===================================================================== base plan, furniture, annotations
  function drawWindow(o, g) {
    drawRect({ x1: o.x1, y1: o.y1, x2: o.x2, y2: o.y2, fill: '#fff' }, g);
    const ln = (x1, y1, x2, y2, k, w) => el('line', { x1, y1, x2, y2, stroke: k, 'stroke-width': w }, g);
    if (o.o === 'v') {
      [0.35, 0.65].forEach((f) => { const x = o.x1 + (o.x2 - o.x1) * f; ln(x, o.y1, x, o.y2, C.glass, 1.2); });
      ln(o.x1, o.y1, o.x2, o.y1, C.wall, 0.8);
      ln(o.x1, o.y2, o.x2, o.y2, C.wall, 0.8);
    } else {
      [0.35, 0.65].forEach((f) => { const y = o.y1 + (o.y2 - o.y1) * f; ln(o.x1, y, o.x2, y, C.glass, 1.2); });
      ln(o.x1, o.y1, o.x1, o.y2, C.wall, 0.8);
      ln(o.x2, o.y1, o.x2, o.y2, C.wall, 0.8);
    }
  }

  function drawDoor(d, g) {
    const hx = d.hinge[0], hy = d.hinge[1], cx = d.closed[0], cy = d.closed[1];
    const vx = cx - hx, vy = cy - hy, r = Math.hypot(vx, vy);
    const a = d.angle * Math.PI / 180, c = Math.cos(a), s = Math.sin(a);
    // rotation on screen: ccw = counterclockwise (y axis pointing down)
    const ex = d.ccw ? hx + vx * c + vy * s : hx + vx * c - vy * s;
    const ey = d.ccw ? hy - vx * s + vy * c : hy + vx * s + vy * c;
    el('line', { x1: hx, y1: hy, x2: ex, y2: ey, stroke: '#5b5b5b', 'stroke-width': 1.8, 'stroke-linecap': 'round' }, g);
    el('path', { d: `M ${cx} ${cy} A ${r} ${r} 0 0 ${d.ccw ? 0 : 1} ${ex.toFixed(2)} ${ey.toFixed(2)}`,
      fill: 'none', stroke: '#9a9a9a', 'stroke-width': 0.8 }, g);
  }

  function drawBase() {
    const g = G.base;
    el('polygon', { points: pts(D.walls), fill: C.wall, stroke: C.wall, 'stroke-width': 1, 'stroke-linejoin': 'round' }, g);
    D.rooms.forEach((room) => {
      el('polygon', { points: pts(room.poly), fill: room.floor || C.floor, stroke: '#2a2a2a', 'stroke-width': 0.5 }, g);
    });
    D.windows.forEach((o) => drawWindow(o, g));
    D.openings.forEach((o) => {
      if (o.poly) el('polygon', { points: pts(o.poly), fill: C.floor }, g);
      else drawRect({ x1: o[0], y1: o[1], x2: o[2], y2: o[3], fill: C.floor }, g);
    });
    D.doors.forEach((d) => drawDoor(d, g));
    D.glass.lines.forEach((l) => {
      el('line', { x1: l[0][0], y1: l[0][1], x2: l[1][0], y2: l[1][1], stroke: C.glass, 'stroke-width': 2.6 }, g);
    });
    D.glass.panels.forEach((r) => drawRect({ x1: r[0], y1: r[1], x2: r[2], y2: r[3], fill: '#d9f0fb', stroke: C.glass, sw: 1.1 }, g));
  }

  function drawAnnotations() {
    const g = G.annotations;
    D.rooms.forEach((room) => {
      drawText({ x: room.label[0], y: room.label[1], t: room.name, size: 11.8, bold: true, color: C.text }, g);
      const sub = room.caption || room.area;
      if (sub) drawText({ x: room.label[0], y: room.label[1] + 15.5, t: sub, size: 8.8, color: '#555' }, g);
    });
    D.annotations.forEach((pr) => drawPrimitive(pr, g));
  }

  function drawRooms() {
    D.rooms.forEach((room) => {
      const n = el('polygon', { points: pts(room.poly), fill: 'transparent', class: 'room', 'data-id': room.id }, G.rooms);
      n.addEventListener('pointerenter', (e) => {
        if (rulerMode()) return;
        showTooltip(`<strong>${esc(room.name)}</strong><span class="tooltip-meta">${esc(room.area || room.caption || '')}</span>`, e);
      });
      n.addEventListener('pointermove', moveTooltip);
      n.addEventListener('pointerleave', hideTooltip);
      n.addEventListener('click', () => { if (!blockClick()) showRoom(room); });
    });
  }

  // ===================================================================== layer elements
  const registry = [];

  function sector(x, y, r, from, to) {
    const a1 = from * Math.PI / 180, a2 = to * Math.PI / 180;
    const x1 = x + r * Math.cos(a1), y1 = y - r * Math.sin(a1);
    const x2 = x + r * Math.cos(a2), y2 = y - r * Math.sin(a2);
    const span = ((to - from) % 360 + 360) % 360;
    return `M ${x} ${y} L ${x1.toFixed(2)} ${y1.toFixed(2)} A ${r} ${r} 0 ${span > 180 ? 1 : 0} 0 ${x2.toFixed(2)} ${y2.toFixed(2)} Z`;
  }

  function circlePath(x, y, r) {
    return `M ${x - r} ${y} a ${r} ${r} 0 1 0 ${2 * r} 0 a ${r} ${r} 0 1 0 ${-2 * r} 0 Z`;
  }

  function drawRange(def) {
    const z = def.range, x = def.xy[0], y = def.xy[1], r = z.r_m / S;
    const g = el('g', { class: 'range', 'data-id': def.id }, G.ranges);
    const d = z.shape === 'circle' ? circlePath(x, y, r) : sector(x, y, r, z.from, z.to);
    const clip = z.clip ? `url(#clip-${z.clip})` : null;
    el('path', { d, fill: z.color, 'fill-opacity': z.opacity || 0.14, stroke: 'none', 'clip-path': clip }, g);
    if (z.outline) el('path', { d, fill: 'none', stroke: z.color, 'stroke-width': 1, 'stroke-opacity': 0.8, 'clip-path': clip }, g);
    (z.spill || []).forEach((roomId) => {
      el('path', { d, fill: hatchPattern(z.color), stroke: 'none', 'clip-path': `url(#clip-${roomId})` }, g);
    });
    return g;
  }

  function drawLabel(def, g) {
    const e = def.label;
    const x = def.xy[0], y = def.xy[1];
    const dx = e.dx || 0, dy = e.dy === undefined ? 13 : e.dy;
    const tx = x + dx, ty = y + dy;
    const gl = el('g', { class: 'label' }, g);
    const color = e.color || '#444';
    const dist = Math.hypot(dx, dy);
    if (dist > 20 && !e.frame) {
      const r0 = (def.size || 9) / 2 + 2.5;
      el('line', { x1: x + dx / dist * r0, y1: y + dy / dist * r0, x2: tx, y2: ty, stroke: color,
        'stroke-width': 0.6, 'stroke-opacity': 0.85 }, gl);
    }
    const t = drawText({ x: tx, y: ty, t: e.text, size: e.size || 7.8, color, bold: !!e.bold,
      italic: !!def.approximate, halo: !e.frame }, gl);
    if (e.frame) {
      try {
        const b = t.getBBox();
        const frame = el('rect', { x: b.x - 2.5, y: b.y - 1, width: b.width + 5, height: b.height + 2, rx: 2.5,
          fill: '#fff', 'fill-opacity': 0.88 }, null);
        gl.insertBefore(frame, t);
      } catch (err) { /* getBBox unavailable — no frame */ }
    }
  }

  function drawDevice(def) {
    const g = el('g', { class: 'device', 'data-id': def.id, tabindex: 0, role: 'button', 'aria-label': def.name }, G.devices);
    if (def.drawing) {
      const gd = el('g', { class: 'shape' }, g);
      def.drawing.forEach((pr) => drawPrimitive(pr, gd));
      if (def.approximate && !def.symbol) approximateBadge(def.xy[0] + 11, def.xy[1] - 11, g);
    }
    if (def.symbol) drawSymbol(def, g);
    if (def.label) drawLabel(def, g);
    const r = (def.size || (def.drawing ? 18 : 9)) / 2 + 6;
    el('circle', { cx: def.xy[0], cy: def.xy[1], r, class: 'ring', fill: 'none', stroke: '#ff006e',
      'stroke-width': 2.2, display: 'none' }, g);

    g.addEventListener('pointerenter', (e) => {
      if (rulerMode()) return;
      const room = roomOf(def);
      showTooltip(`<strong>${esc(def.name)}</strong>` +
        `<span class="tooltip-meta">${esc(STATUS_NAME[def.status] || '')}${room ? ' · ' + esc(room.name) : ' · poza mieszkaniem'}` +
        `${def.approximate ? ' · położenie orientacyjne' : ''}</span>`, e);
    });
    g.addEventListener('pointermove', moveTooltip);
    g.addEventListener('pointerleave', hideTooltip);
    g.addEventListener('click', (e) => { if (blockClick()) return; e.stopPropagation(); selectDevice(def.id); });
    g.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); selectDevice(def.id); } });
    return g;
  }

  function drawZone(def) {
    const g = el('g', { class: 'zone', 'data-id': def.id }, G.zones);
    const fill = def.pattern === 'crosshatch' ? crosshatchPattern(def.color) : hatchPattern(def.color);
    def.rooms.forEach((roomId) => {
      const room = ROOMS.get(roomId);
      if (room) el('polygon', { points: pts(room.poly), fill, stroke: 'none' }, g);
    });
    (def.labels || []).forEach((e) => {
      drawText({ x: e.xy[0], y: e.xy[1], t: e.t, size: 7.8, italic: true, color: e.color || '#5f5f5f' }, g);
    });
    attachInfo(g, def);
    return g;
  }

  function drawLine(def) {
    const g = el('g', { class: 'line', 'data-id': def.id }, G.lines);
    el('line', { x1: def.from[0], y1: def.from[1], x2: def.to[0], y2: def.to[1], stroke: def.color || '#555',
      'stroke-width': 1, 'stroke-dasharray': '3 3' }, g);
    const t = def.t === undefined ? 0.5 : def.t;
    const dist = Math.hypot(def.to[0] - def.from[0], def.to[1] - def.from[1]) * S;
    drawText({ x: def.from[0] + (def.to[0] - def.from[0]) * t + (def.dx || 0), y: def.from[1] + (def.to[1] - def.from[1]) * t + (def.dy || 0),
      t: def.text || ('≈ ' + formatNumber(dist, 1) + ' m'), size: 8.2, color: '#333' }, g);
    attachInfo(g, Object.assign({ description: 'Odległość w linii prostej: ' + formatNumber(dist, 2) + ' m.' }, def));
    return g;
  }

  function drawNote(def) {
    const g = el('g', { class: 'note', 'data-id': def.id }, G.lines);
    const x = def.xy[0], y = def.xy[1], dx = def.dx || 0, dy = def.dy || 0;
    const tx = x + dx, ty = y + dy;
    let r0 = 0;
    if (def.circle_m) {
      r0 = def.circle_m / S;
      el('circle', { cx: x, cy: y, r: r0, fill: 'none', stroke: def.color, 'stroke-width': 1.2, 'stroke-dasharray': '4 3' }, g);
    }
    const dist = Math.hypot(dx, dy);
    if (dist > 4) {
      el('line', { x1: x + dx / dist * r0, y1: y + dy / dist * r0, x2: tx, y2: ty, stroke: def.color,
        'stroke-width': 0.6 }, g);
    }
    drawText({ x: tx, y: ty, t: def.text, size: 7.6, italic: true, color: def.color }, g);
    attachInfo(g, def);
    return g;
  }

  // dimension from the PDF plan: extension lines from the wall edge, dimension line with arrowheads, value in cm
  function drawDimension(def) {
    const g = el('g', { class: 'dimension', 'data-id': def.id }, G.lines);
    const k = def.color || '#1f4fd8';
    [[def.e1, def.p1], [def.e2, def.p2]].forEach((pair) => {
      const e = pair[0], p = pair[1];
      const len = Math.hypot(p[0] - e[0], p[1] - e[1]);
      if (len < 1e-6) return;
      const ux = (p[0] - e[0]) / len, uy = (p[1] - e[1]) / len;
      el('line', { x1: e[0], y1: e[1], x2: p[0] + ux * 1.5, y2: p[1] + uy * 1.5, stroke: k, 'stroke-width': 0.45,
        'stroke-opacity': 0.75 }, g);
    });
    el('line', { x1: def.p1[0], y1: def.p1[1], x2: def.p2[0], y2: def.p2[1], stroke: k, 'stroke-width': 0.7,
      'marker-start': dimensionArrowhead(k), 'marker-end': dimensionArrowhead(k) }, g);
    // a wide, invisible band makes the thin line easier to hover
    el('line', { x1: def.p1[0], y1: def.p1[1], x2: def.p2[0], y2: def.p2[1], stroke: 'transparent', 'stroke-width': 7,
      class: 'band' }, g);
    drawText({ x: def.t[0], y: def.t[1], t: def.text, size: 6.6, color: k, rot: def.rot || null }, g);
    attachInfo(g, def);
    return g;
  }

  // group of identical points (e.g. the downlights of one room) — one entry in search and in the card
  function drawPoints(def) {
    const g = el('g', { class: 'points', 'data-id': def.id }, G.devices);
    def.points.forEach((p) => drawSymbol({ xy: p, symbol: def.symbol, color: def.color, outline: def.outline, size: def.size || 7 }, g));
    attachInfo(g, def);
    return g;
  }

  // floor area: floor heating loop (pipe pattern) or HPS area (plain); fill, outline, label and caption
  function drawArea(def) {
    const g = el('g', { class: 'area', 'data-id': def.id }, G.areas);
    el('polygon', { points: pts(def.poly), fill: def.color, 'fill-opacity': def.plain ? 0.16 : 0.12, stroke: 'none' }, g);
    el('polygon', { points: pts(def.poly), fill: def.plain ? 'none' : pipePattern(def.color), stroke: def.color, 'stroke-width': 1.2,
      'stroke-dasharray': def.dash || '6 3', 'stroke-linejoin': 'round', class: 'outline' }, g);
    if (def.label) {
      const r = def.labelSize || 19;
      drawText({ x: def.label[0], y: def.label[1], t: def.letter, size: r, bold: true, color: def.color }, g);
      if (def.caption) drawText({ x: def.label[0], y: def.label[1] + r, t: def.caption, size: 7.6, color: def.color }, g);
    }
    attachInfo(g, def);
    return g;
  }

  function attachInfo(g, def) {
    g.addEventListener('pointerenter', (e) => {
      if (rulerMode()) return;
      showTooltip(`<strong>${esc(def.name || def.text)}</strong>${def.description ? `<span class="tooltip-meta">${esc(def.description)}</span>` : ''}`, e);
    });
    g.addEventListener('pointermove', moveTooltip);
    g.addEventListener('pointerleave', hideTooltip);
    g.addEventListener('click', (e) => {
      if (blockClick()) return;
      e.stopPropagation();
      showInfo(def);
    });
  }

  // drawing order within a group: equipment drawn as a shape (washing machine, dishwasher) below the sensor markers
  function drawOrder(def) {
    if (def.type === 'device' && def.drawing && !def.symbol) return 0;
    if (def.type === 'points') return 1;
    return 2;
  }

  function drawElements() {
    D.elements.slice().sort((a, b) => drawOrder(a) - drawOrder(b)).forEach((def) => {
      const entry = { def, g: null, gr: null };
      if (def.type === 'device') {
        entry.g = drawDevice(def);
        if (def.range) entry.gr = drawRange(def);
      } else if (def.type === 'zone') entry.g = drawZone(def);
      else if (def.type === 'line') entry.g = drawLine(def);
      else if (def.type === 'note') entry.g = drawNote(def);
      else if (def.type === 'dimension') entry.g = drawDimension(def);
      else if (def.type === 'points') entry.g = drawPoints(def);
      else if (def.type === 'area') entry.g = drawArea(def);
      if (entry.g) registry.push(entry);
    });
  }

  // ===================================================================== visibility
  function isVisible(def) {
    const layer = def.layers.some((id) => state.layers.has(id));
    const status = !def.status || state.statuses.has(def.status);
    return layer && status;
  }

  function apply() {
    G.furniture.setAttribute('display', state.layers.has(FURNITURE_LAYER) ? 'inline' : 'none');
    G.furniture.setAttribute('opacity', state.furnitureOpacity);
    G.annotations.setAttribute('display', state.layers.has(ANNOTATIONS_LAYER) ? 'inline' : 'none');
    G.ranges.setAttribute('display', state.ranges ? 'inline' : 'none');
    svg.classList.toggle('no-labels', !state.labels);
    registry.forEach((entry) => {
      const v = isVisible(entry.def);
      entry.g.setAttribute('display', v ? 'inline' : 'none');
      if (entry.gr) entry.gr.setAttribute('display', v ? 'inline' : 'none');
    });
    refreshPanel();
    refreshLegend();
    saveHash();
  }

  // number of elements in a layer: devices, dimensions, loops and single light points
  function countElements(layerId) {
    return D.elements.filter((d) => d.layers.indexOf(layerId) >= 0).reduce((n, d) => {
      if (d.type === 'device' || d.type === 'dimension' || d.type === 'area') return n + 1;
      if (d.type === 'points') return n + d.points.length;
      return n;
    }, 0);
  }

  // ===================================================================== panel
  const layerCheckboxes = new Map();

  function buildPanel() {
    const viewButtons = document.getElementById('views');
    D.views.forEach((v) => {
      h('button', { type: 'button', class: 'view', 'data-id': v.id, onclick: () => setView(v.id) }, viewButtons, v.name);
    });

    const list = document.getElementById('layer-list');
    D.layers.forEach((l) => {
      const lab = h('label', { class: 'layer', title: l.description || '' }, list);
      const cb = h('input', { type: 'checkbox', 'data-id': l.id }, lab);
      cb.addEventListener('change', () => {
        if (cb.checked) state.layers.add(l.id); else state.layers.delete(l.id);
        state.view = null;
        apply();
      });
      layerCheckboxes.set(l.id, cb);
      h('span', { class: 'swatch', style: 'background:' + l.color }, lab);
      h('span', { class: 'name' }, lab, l.name);
      const n = countElements(l.id);
      if (n) h('span', { class: 'counter', title: 'liczba elementów w warstwie' }, lab, String(n));
    });

    document.getElementById('layers-all').addEventListener('click', () => {
      D.layers.forEach((l) => state.layers.add(l.id));
      state.view = null;
      apply();
    });
    document.getElementById('layers-none').addEventListener('click', () => {
      state.layers = new Set();
      state.view = null;
      apply();
    });

    document.querySelectorAll('.statuses input').forEach((cb) => {
      cb.addEventListener('change', () => {
        const s = cb.getAttribute('data-status');
        if (cb.checked) state.statuses.add(s); else state.statuses.delete(s);
        apply();
      });
    });

    const cbRanges = document.getElementById('show-ranges');
    cbRanges.addEventListener('change', () => { state.ranges = cbRanges.checked; apply(); });
    const cbLabels = document.getElementById('show-labels');
    cbLabels.addEventListener('change', () => { state.labels = cbLabels.checked; apply(); });
    const slider = document.getElementById('furniture-opacity');
    slider.addEventListener('input', () => { state.furnitureOpacity = slider.value / 100; apply(); });

    const footer = document.getElementById('footer');
    footer.innerHTML =
      `<p>${esc(D.meta.source)} Skala: 1 px rzutu ≈ ${formatNumber(S * 100, 2)} cm. Góra rysunku = ściana z drzwiami wejściowymi.</p>` +
      `<p>Aktualizacja: ${esc(D.meta.updated)}. Dane: <code>data.js</code> oraz <code>layers.js</code> (wymiary, światła, ogrzewanie — generowane z <code>layers.json</code>).</p>` +
      '<p><kbd>/</kbd> szukaj · <kbd>R</kbd> linijka · <kbd>F</kbd> dopasuj · <kbd>+</kbd> <kbd>−</kbd> zoom · <kbd>Esc</kbd> zamknij</p>';
  }

  function refreshPanel() {
    layerCheckboxes.forEach((cb, id) => {
      cb.checked = state.layers.has(id);
      cb.parentElement.classList.toggle('off', !cb.checked);
    });
    document.querySelectorAll('.statuses input').forEach((cb) => { cb.checked = state.statuses.has(cb.getAttribute('data-status')); });
    document.getElementById('show-ranges').checked = state.ranges;
    document.getElementById('show-labels').checked = state.labels;
    const slider = document.getElementById('furniture-opacity');
    slider.value = Math.round(state.furnitureOpacity * 100);
    slider.disabled = !state.layers.has(FURNITURE_LAYER);
    document.getElementById('furniture-opacity-value').textContent = Math.round(state.furnitureOpacity * 100) + '%';
    document.querySelectorAll('.view').forEach((b) => b.classList.toggle('active', b.getAttribute('data-id') === state.view));
  }

  function setView(id, noApply) {
    const v = D.views.find((x) => x.id === id);
    if (!v) return;
    state.view = id;
    state.layers = new Set(v.layers === '*' ? D.layers.map((l) => l.id) : v.layers);
    state.statuses = new Set(STATUSES);
    if (typeof v.furnitureOpacity === 'number') state.furnitureOpacity = v.furnitureOpacity;
    if (!noApply) apply();
  }

  // ----- legend
  const STATUS_LEGEND = [
    { symbol: 'circle', color: '#9aa5b1', outline: '#fff', text: 'istnieje' },
    { symbol: 'circle', color: '#9aa5b1', outline: '#fff', status: 'planned', text: 'planowane (kreskowany pierścień)' },
    { symbol: 'circle', color: '#9aa5b1', outline: '#fff', status: 'proposed', text: 'propozycja (kropkowany pierścień)' },
    { symbol: 'circle', color: '#9aa5b1', outline: '#fff', approximate: true, text: 'położenie orientacyjne' }
  ];

  function drawSwatch(it, parent, cx, cy) {
    if (it.symbol) {
      drawSymbol({ xy: [cx, cy], symbol: it.symbol, color: it.color, outline: it.outline, size: it.size || 10,
        letter: it.letter, status: it.status, approximate: it.approximate, direction: it.direction }, parent);
    } else if (it.pattern === 'dimension') {
      el('line', { x1: cx - 9, y1: cy - 5, x2: cx - 9, y2: cy + 3, stroke: it.color, 'stroke-width': 0.7 }, parent);
      el('line', { x1: cx + 9, y1: cy - 5, x2: cx + 9, y2: cy + 3, stroke: it.color, 'stroke-width': 0.7 }, parent);
      el('line', { x1: cx - 9, y1: cy, x2: cx + 9, y2: cy, stroke: it.color, 'stroke-width': 1,
        'marker-start': dimensionArrowhead(it.color), 'marker-end': dimensionArrowhead(it.color) }, parent);
    } else if (it.pattern === 'area') {
      el('rect', { x: cx - 9, y: cy - 7, width: 18, height: 14, rx: 1.5, fill: it.color, 'fill-opacity': 0.14 }, parent);
      el('rect', { x: cx - 9, y: cy - 7, width: 18, height: 14, rx: 1.5, fill: pipePattern(it.color), stroke: it.color,
        'stroke-width': 1, 'stroke-dasharray': it.dash || '4 2' }, parent);
    } else if (it.pattern === 'area-plain') {
      el('rect', { x: cx - 9, y: cy - 7, width: 18, height: 14, rx: 1.5, fill: it.color, 'fill-opacity': 0.16, stroke: it.color,
        'stroke-width': 1, 'stroke-dasharray': it.dash || '4 2' }, parent);
    } else if (it.pattern === 'range') {
      el('rect', { x: cx - 9, y: cy - 6, width: 18, height: 12, rx: 2, fill: it.color, 'fill-opacity': 0.32 }, parent);
    } else if (it.pattern === 'hatch' || it.pattern === 'crosshatch') {
      el('rect', { x: cx - 9, y: cy - 6, width: 18, height: 12, rx: 2,
        fill: it.pattern === 'crosshatch' ? crosshatchPattern(it.color) : hatchPattern(it.color), stroke: it.color, 'stroke-width': 0.6 }, parent);
    } else if (it.pattern === 'line') {
      el('line', { x1: cx - 9, y1: cy, x2: cx + 9, y2: cy, stroke: it.color, 'stroke-width': it.sw || 1.6,
        'stroke-dasharray': it.dash }, parent);
    } else if (it.pattern === 'rect') {
      el('rect', { x: cx - 7, y: cy - 7, width: 14, height: 14, rx: 2, fill: it.color, stroke: it.outline || '#555',
        'stroke-width': 1, 'stroke-dasharray': it.dash }, parent);
    } else if (it.pattern === 'text') {
      drawText({ x: cx, y: cy, t: 'Aa', size: 9, italic: true, color: it.color, halo: false }, parent);
    }
  }

  function legendSwatch(it) {
    const s = document.createElementNS(NS, 'svg');
    s.setAttribute('viewBox', '0 0 22 22');
    s.setAttribute('width', '22');
    s.setAttribute('height', '22');
    s.setAttribute('class', 'legend-swatch');
    s.setAttribute('aria-hidden', 'true');
    drawSwatch(it, s, 11, 11);
    return s;
  }

  function activeLegends() {
    return D.layers.filter((l) => state.layers.has(l.id) && l.legend && l.legend.length);
  }

  function refreshLegend() {
    const box = document.getElementById('legend');
    clear(box);
    const active = activeLegends();
    if (!active.length) {
      h('div', { class: 'empty' }, box, 'Włącz warstwę z urządzeniami, żeby zobaczyć legendę.');
      return;
    }
    active.forEach((l) => {
      h('h3', null, box, l.name);
      const ul = h('ul', null, box);
      l.legend.forEach((it) => {
        const li = h('li', null, ul);
        li.appendChild(legendSwatch(it));
        h('span', null, li, it.text);
      });
    });
    h('h3', null, box, 'Status i położenie');
    const ul = h('ul', null, box);
    STATUS_LEGEND.forEach((it) => {
      const li = h('li', null, ul);
      li.appendChild(legendSwatch(it));
      h('span', null, li, it.text);
    });
  }

  // ===================================================================== tooltip and details
  function showTooltip(html, e) {
    tooltip.innerHTML = html;
    tooltip.hidden = false;
    moveTooltip(e);
  }

  function moveTooltip(e) {
    if (tooltip.hidden) return;
    const r = svg.getBoundingClientRect();
    let x = e.clientX - r.left + 14, y = e.clientY - r.top + 16;
    const w = tooltip.offsetWidth, hh = tooltip.offsetHeight;
    if (x + w > r.width - 8) x = e.clientX - r.left - w - 14;
    if (y + hh > r.height - 8) y = e.clientY - r.top - hh - 14;
    tooltip.style.left = Math.max(4, x) + 'px';
    tooltip.style.top = Math.max(4, y) + 'px';
  }

  function hideTooltip() { tooltip.hidden = true; }

  function statusTag(def) {
    return def.status ? `<span class="tag s-${def.status}">${esc(STATUS_NAME[def.status])}</span>` : '';
  }

  function layerTags(def) {
    return def.layers.map((id) => {
      const l = LAYERS.get(id);
      return l ? `<span class="tag"><span class="dot" style="background:${l.color}"></span>${esc(l.name)}</span>` : '';
    }).join('');
  }

  function linksHtml(def) {
    if (!def.links || !def.links.length) return '';
    return '<ul class="links">' + def.links.map((l) => `<li><a href="${esc(l.href)}" target="_blank" rel="noopener">${esc(l.text)} ↗</a></li>`).join('') + '</ul>';
  }

  function openCard(html) {
    card.innerHTML = '<button type="button" class="close" aria-label="Zamknij">×</button>' + html;
    card.hidden = false;
    card.querySelector('.close').addEventListener('click', closeCard);
  }

  function closeCard() {
    card.hidden = true;
    setSelected(null);
    setRoom(null);
  }

  function setSelected(id) {
    if (state.selected) {
      const previous = svg.querySelector(`.device[data-id="${CSS.escape(state.selected)}"]`);
      if (previous) previous.classList.remove('selected');
    }
    state.selected = id;
    if (id) {
      const current = svg.querySelector(`.device[data-id="${CSS.escape(id)}"]`);
      if (current) current.classList.add('selected');
    }
    saveHash();
  }

  function setRoom(id) {
    svg.querySelectorAll('.room.active').forEach((n) => n.classList.remove('active'));
    state.room = id;
    if (id) {
      const n = svg.querySelector(`.room[data-id="${CSS.escape(id)}"]`);
      if (n) n.classList.add('active');
    }
  }

  function selectDevice(id) {
    const def = ELEMENTS.get(id);
    if (!def) return;
    setRoom(null);
    setSelected(id);
    const room = roomOf(def);
    const x = (def.xy[0] - D.meta.origin[0]) * S, y = (D.meta.origin[1] - def.xy[1]) * S;
    let range = '';
    if (def.range) {
      const z = def.range;
      range = `<p>Zasięg na planie: ok. ${formatNumber(z.r_m, 1)} m` +
        (z.shape === 'sector' ? `, kąt ${Math.round(((z.to - z.from) % 360 + 360) % 360)}°` : '') + ' (orientacyjnie).</p>';
    }
    openCard(
      `<div class="tags">${layerTags(def)}</div>` +
      `<h2>${esc(def.name)}</h2>` +
      (def.model ? `<div class="model">${esc(def.model)}</div>` : '') +
      `<div class="tags">${statusTag(def)}<span class="tag">${room ? esc(room.name) : 'poza mieszkaniem'}</span>` +
      (def.approximate ? '<span class="tag approx">położenie orientacyjne</span>' : '') + '</div>' +
      (def.description ? `<p>${esc(def.description)}</p>` : '') +
      (def.notes ? `<p class="notes">${esc(def.notes)}</p>` : '') +
      range + linksHtml(def) +
      `<div class="coords">Położenie: ${formatNumber(x, 2)} m od lewej ściany, ${formatNumber(y, 2)} m od dolnej ściany (narożnik sypialni przy oknie).</div>`
    );
  }

  function showInfo(def) {
    setSelected(null);
    setRoom(null);
    openCard(
      `<div class="tags">${layerTags(def)}</div>` +
      `<h2>${esc(def.name || def.text)}</h2>` +
      (def.description ? `<p>${esc(def.description)}</p>` : '') + linksHtml(def)
    );
  }

  function showRoom(room) {
    setSelected(null);
    setRoom(room.id);
    const items = D.elements.filter((d) => (d.type === 'device' || d.type === 'points' || d.type === 'area') &&
      roomOf(d) === room);
    const groups = new Map();
    items.forEach((d) => {
      const l = d.layers[0];
      if (!groups.has(l)) groups.set(l, []);
      groups.get(l).push(d);
    });
    let list = '';
    D.layers.forEach((l) => {
      const g = groups.get(l.id);
      if (!g) return;
      list += `<div class="group"><h3>${esc(l.name)}</h3>` + g.map((d) => (
        `<button type="button" data-id="${esc(d.id)}" class="${isVisible(d) ? '' : 'hidden-device'}">` +
        `<span class="dot" style="display:inline-block;width:8px;height:8px;border-radius:50%;background:${l.color}"></span>` +
        `${esc(d.name)}</button>`)).join('') + '</div>';
    });
    openCard(
      `<h2>${esc(room.name)}</h2>` +
      `<div class="model">${esc(room.area || room.caption || '')}</div>` +
      (room.description ? `<p>${esc(room.description)}</p>` : '') +
      (list || '<p class="model">Brak urządzeń na planie.</p>')
    );
    card.querySelectorAll('.group button').forEach((b) => {
      b.addEventListener('click', () => goTo(b.getAttribute('data-id')));
    });
  }

  // ===================================================================== search
  function highlight(ids) {
    const set = ids ? new Set(ids) : null;
    registry.forEach((entry) => {
      if (entry.def.type !== 'device') return;
      entry.g.classList.toggle('match', !!set && set.has(entry.def.id));
    });
  }

  function ensureVisible(def) {
    let changed = false;
    if (!def.layers.some((id) => state.layers.has(id))) { state.layers.add(def.layers[0]); changed = true; }
    if (def.status && !state.statuses.has(def.status)) { state.statuses.add(def.status); changed = true; }
    if (changed) { state.view = null; apply(); }
  }

  function goTo(id) {
    const def = ELEMENTS.get(id);
    if (!def) return;
    ensureVisible(def);
    if (def.xy) {
      const w = Math.min(state.v.w, 520);
      animate({ x: def.xy[0] - w / 2, y: def.xy[1] - (state.v.h * w / state.v.w) / 2, w, h: state.v.h * w / state.v.w });
    }
    if (def.type === 'device') selectDevice(id); else showInfo(def);
  }

  function search() {
    const q = foldText(searchField.value.trim());
    clear(results);
    if (!q) { highlight(null); return; }
    const hits = D.elements.filter((d) => foldText([d.name, d.model, d.description, d.notes, d.text,
      d.label && d.label.text, d.id].join(' ')).indexOf(q) >= 0);
    const rooms = D.rooms.filter((r) => foldText(r.name + ' ' + (r.description || '')).indexOf(q) >= 0);
    if (!hits.length && !rooms.length) {
      h('div', { class: 'no-results' }, results, 'Brak wyników.');
      highlight(null);
      return;
    }
    rooms.slice(0, 4).forEach((r) => {
      const b = h('button', { type: 'button', class: 'result', role: 'option' }, results);
      h('span', null, b, r.name);
      h('small', null, b, 'pomieszczenie');
      b.addEventListener('click', () => showRoom(r));
    });
    hits.slice(0, 14).forEach((d) => {
      const b = h('button', { type: 'button', class: 'result', role: 'option' }, results);
      h('span', { class: 'swatch', style: 'background:' + layerColor(d.layers[0]) }, b);
      h('span', null, b, d.name || d.text);
      const room = roomOf(d);
      h('small', null, b, room ? room.name : (d.xy ? 'poza mieszkaniem' : ''));
      b.addEventListener('click', () => goTo(d.id));
      b.addEventListener('mouseenter', () => highlight([d.id]));
      b.addEventListener('mouseleave', () => highlight(hits.map((t) => t.id)));
    });
    highlight(hits.map((t) => t.id));
  }

  // ===================================================================== zoom and panning
  function setViewBox(v) {
    state.v = v;
    svg.setAttribute('viewBox', `${v.x.toFixed(2)} ${v.y.toFixed(2)} ${v.w.toFixed(2)} ${v.h.toFixed(2)}`);
  }

  function svgPoint(cx, cy) {
    const p = svg.createSVGPoint();
    p.x = cx;
    p.y = cy;
    return p.matrixTransform(svg.getScreenCTM().inverse());
  }

  function zoom(f, cx, cy) {
    const v = state.v;
    const w = clamp(v.w * f, MIN_W, MAX_W);
    const k = w / v.w;
    setViewBox({ x: cx - (cx - v.x) * k, y: cy - (cy - v.y) * k, w, h: v.h * k });
  }

  function zoomCenter(f) {
    const v = state.v;
    const target = { w: clamp(v.w * f, MIN_W, MAX_W) };
    target.h = v.h * target.w / v.w;
    target.x = v.x + (v.w - target.w) / 2;
    target.y = v.y + (v.h - target.h) / 2;
    animate(target, 180);
  }

  let animation = null;
  function animate(target, ms) {
    const start = Object.assign({}, state.v), t0 = performance.now(), duration = ms || 320;
    if (animation) cancelAnimationFrame(animation);
    function step(t) {
      const u = Math.min(1, (t - t0) / duration);
      const e = u < 0.5 ? 2 * u * u : 1 - Math.pow(-2 * u + 2, 2) / 2;
      setViewBox({ x: start.x + (target.x - start.x) * e, y: start.y + (target.y - start.y) * e,
        w: start.w + (target.w - start.w) * e, h: start.h + (target.h - start.h) * e });
      animation = u < 1 ? requestAnimationFrame(step) : null;
    }
    animation = requestAnimationFrame(step);
  }

  const pointers = new Map();
  let drag = null, pinch = null, moved = false;

  function blockClick() { return moved; }

  svg.addEventListener('wheel', (e) => {
    e.preventDefault();
    const p = svgPoint(e.clientX, e.clientY);
    const delta = e.deltaMode === 1 ? e.deltaY * 33 : e.deltaY;
    zoom(Math.pow(1.0016, delta), p.x, p.y);
  }, { passive: false });

  function centerAndDistance() {
    const [a, b] = Array.from(pointers.values());
    return { d: Math.hypot(a.x - b.x, a.y - b.y) || 1, cx: (a.x + b.x) / 2, cy: (a.y + b.y) / 2 };
  }

  svg.addEventListener('pointerdown', (e) => {
    if (e.pointerType === 'mouse' && e.button !== 0) return;
    pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (pointers.size === 1) {
      drag = { x: e.clientX, y: e.clientY, v: Object.assign({}, state.v) };
      pinch = null;
      moved = false;
    } else if (pointers.size === 2) {
      drag = null;
      pinch = { start: centerAndDistance(), v: Object.assign({}, state.v) };
      moved = true;
    }
  });

  svg.addEventListener('pointermove', (e) => {
    if (rulerMode()) rulerMove(e);
    if (!pointers.has(e.pointerId)) return;
    pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (pointers.size === 2 && pinch) {
      const p0 = pinch, now = centerAndDistance();
      setViewBox(Object.assign({}, p0.v));
      const p = svgPoint(p0.start.cx, p0.start.cy);
      zoom(p0.start.d / now.d, p.x, p.y);
      const k = svg.getScreenCTM().a;
      setViewBox(Object.assign({}, state.v, { x: state.v.x - (now.cx - p0.start.cx) / k, y: state.v.y - (now.cy - p0.start.cy) / k }));
      return;
    }
    if (!drag) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (!moved && Math.hypot(dx, dy) < 4) return;
    if (!moved) {
      moved = true;
      try { svg.setPointerCapture(e.pointerId); } catch (err) { /* no pointer capture */ }
      svg.classList.add('panning');
      hideTooltip();
    }
    const k = svg.getScreenCTM().a;
    setViewBox(Object.assign({}, drag.v, { x: drag.v.x - dx / k, y: drag.v.y - dy / k }));
  });

  function endPointer(e) {
    pointers.delete(e.pointerId);
    if (pointers.size < 2) pinch = null;
    if (pointers.size === 0) {
      drag = null;
      svg.classList.remove('panning');
    }
  }
  svg.addEventListener('pointerup', endPointer);
  svg.addEventListener('pointercancel', endPointer);
  svg.addEventListener('pointerleave', (e) => { if (e.pointerType === 'mouse' && !moved) hideTooltip(); });

  svg.addEventListener('dblclick', (e) => {
    if (rulerMode()) return;
    const p = svgPoint(e.clientX, e.clientY);
    const v = state.v, w = clamp(v.w * 0.55, MIN_W, MAX_W), k = w / v.w;
    animate({ x: p.x - (p.x - v.x) * k, y: p.y - (p.y - v.y) * k, w, h: v.h * k }, 220);
  });

  svg.addEventListener('click', (e) => {
    if (moved || rulerMode()) return;
    if (e.target === svg) closeCard();
  });

  // ===================================================================== ruler
  const ruler = { active: false, a: null, b: null };
  const rulerButton = document.getElementById('ruler-toggle');

  function rulerMode() { return ruler.active; }

  function toggleRuler(on) {
    ruler.active = on === undefined ? !ruler.active : on;
    rulerButton.classList.toggle('active', ruler.active);
    svg.classList.toggle('ruler-mode', ruler.active);
    ruler.a = null;
    ruler.b = null;
    clear(G.ruler);
    hideTooltip();
    measureBox.hidden = !ruler.active;
    measureBox.textContent = 'Kliknij punkt początkowy (Shift — poziomo lub pionowo)';
  }

  function snap(a, p, shift) {
    if (!shift || !a) return p;
    return Math.abs(p[0] - a[0]) > Math.abs(p[1] - a[1]) ? [p[0], a[1]] : [a[0], p[1]];
  }

  function drawMeasurement(b) {
    clear(G.ruler);
    const a = ruler.a;
    if (!a) return;
    const k = '#d62828';
    el('circle', { cx: a[0], cy: a[1], r: 2.6, fill: k }, G.ruler);
    if (!b) return;
    el('line', { x1: a[0], y1: a[1], x2: b[0], y2: b[1], stroke: k, 'stroke-width': 1.6, 'stroke-dasharray': '5 3' }, G.ruler);
    el('circle', { cx: b[0], cy: b[1], r: 2.6, fill: k }, G.ruler);
    const m = Math.hypot(b[0] - a[0], b[1] - a[1]) * S;
    drawText({ x: (a[0] + b[0]) / 2, y: (a[1] + b[1]) / 2 - 9, t: formatNumber(m, 2) + ' m', size: 10, bold: true, color: k }, G.ruler);
    measureBox.textContent = `Odległość: ${formatNumber(m, 2)} m (${Math.round(m * 100)} cm)` +
      (ruler.b ? ' · kliknij, żeby zmierzyć od nowa' : '');
  }

  function rulerMove(e) {
    if (!ruler.a || ruler.b) return;
    const p = svgPoint(e.clientX, e.clientY);
    drawMeasurement(snap(ruler.a, [p.x, p.y], e.shiftKey));
  }

  svg.addEventListener('click', (e) => {
    if (!rulerMode() || moved) return;
    e.stopPropagation();
    e.preventDefault();
    const p = svgPoint(e.clientX, e.clientY);
    if (!ruler.a || ruler.b) {
      ruler.a = [p.x, p.y];
      ruler.b = null;
      drawMeasurement(null);
      measureBox.textContent = 'Kliknij punkt końcowy';
    } else {
      ruler.b = snap(ruler.a, [p.x, p.y], e.shiftKey);
      drawMeasurement(ruler.b);
    }
  }, true);

  // ===================================================================== export and print
  function activeLayerNames() {
    return D.layers.filter((l) => state.layers.has(l.id) && l.id !== FURNITURE_LAYER && l.id !== ANNOTATIONS_LAYER).map((l) => l.name);
  }

  function prepareSvg(widthPx) {
    const active = activeLegends();
    // the legend patterns must exist in <defs> before the copy is made
    active.forEach((l) => l.legend.forEach((it) => {
      if (it.pattern === 'hatch') hatchPattern(it.color);
      if (it.pattern === 'crosshatch') crosshatchPattern(it.color);
      if (it.pattern === 'area') pipePattern(it.color);
      if (it.pattern === 'dimension') dimensionArrowhead(it.color);
    }));
    const copy = svg.cloneNode(true);
    copy.setAttribute('xmlns', NS);
    copy.removeAttribute('class');
    copy.querySelectorAll('[display="none"]').forEach((n) => n.remove());
    const rooms = copy.querySelector('#g-rooms');
    if (rooms) rooms.remove();
    copy.querySelectorAll('.ring').forEach((n) => n.remove());
    if (!state.labels) copy.querySelectorAll('.label').forEach((n) => n.remove());

    // title above the plan and legend below it
    const names = activeLayerNames();
    const titleLines = [];
    for (let i = 0; i < names.length; i += 4) titleLines.push(names.slice(i, i + 4).join(' · '));
    const top = 24 + titleLines.length * 12;
    const rows = [];
    active.forEach((l) => {
      rows.push({ heading: l.name });
      l.legend.forEach((it) => rows.push(it));
    });
    if (active.length) {
      rows.push({ heading: 'Status i położenie' });
      STATUS_LEGEND.forEach((it) => rows.push(it));
    }
    const columns = 4, perColumn = Math.ceil(rows.length / columns), step = 14;
    const bottom = rows.length ? perColumn * step + 18 : 0;
    const vb = { x: FULL.x, y: FULL.y - top, w: FULL.w, h: FULL.h + top + bottom };
    const heightPx = Math.round(widthPx * vb.h / vb.w);
    copy.setAttribute('viewBox', `${vb.x} ${vb.y} ${vb.w} ${vb.h}`);
    copy.setAttribute('width', widthPx);
    copy.setAttribute('height', heightPx);

    const bg = el('rect', { x: vb.x, y: vb.y, width: vb.w, height: vb.h, fill: '#fff' });
    copy.insertBefore(bg, copy.firstChild.nextSibling);
    const header = el('g', null, copy);
    drawText({ x: vb.x + 10, y: vb.y + 13, t: 'Plan mieszkania', size: 13, bold: true, color: '#2f2f2f', anchor: 'start', halo: false }, header);
    titleLines.forEach((ln, i) => {
      drawText({ x: vb.x + 10, y: vb.y + 28 + i * 12, t: (i === 0 ? 'Warstwy: ' : '') + ln, size: 9, color: '#5b6570', anchor: 'start', halo: false }, header);
    });
    drawText({ x: vb.x + vb.w - 10, y: vb.y + 13, t: D.meta.updated, size: 8, color: '#8a939c', anchor: 'end', halo: false }, header);

    if (rows.length) {
      const legend = el('g', null, copy);
      const y0 = FULL.y + FULL.h + 10, colWidth = (vb.w - 20) / columns;
      rows.forEach((row, i) => {
        const x = vb.x + 10 + Math.floor(i / perColumn) * colWidth;
        const y = y0 + (i % perColumn) * step + 6;
        if (row.heading) {
          drawText({ x, y, t: row.heading, size: 8.6, bold: true, color: '#2f2f2f', anchor: 'start', halo: false }, legend);
        } else {
          drawSwatch(Object.assign({}, row, { size: 9 }), legend, x + 9, y);
          drawText({ x: x + 23, y, t: row.text, size: 8.2, color: '#3a3f45', anchor: 'start', halo: false }, legend);
        }
      });
    }
    return { content: new XMLSerializer().serializeToString(copy), width: widthPx, height: heightPx };
  }

  function download(name, blob) {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = name;
    document.body.appendChild(a);
    a.click();
    setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1500);
  }

  function exportSvg() {
    const result = prepareSvg(Math.round(FULL.w * 1.6));
    download('plan-mieszkania.svg', new Blob([result.content], { type: 'image/svg+xml;charset=utf-8' }));
  }

  function exportPng() {
    const result = prepareSvg(2600);
    const img = new Image();
    img.onload = () => {
      const c = document.createElement('canvas');
      c.width = result.width;
      c.height = result.height;
      const ctx = c.getContext('2d');
      ctx.fillStyle = '#fff';
      ctx.fillRect(0, 0, c.width, c.height);
      ctx.drawImage(img, 0, 0, c.width, c.height);
      c.toBlob((b) => { if (b) download('plan-mieszkania.png', b); }, 'image/png');
    };
    img.onerror = () => alert('Nie udało się utworzyć obrazu PNG — spróbuj eksportu SVG.');
    img.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(result.content);
  }

  // ===================================================================== page address (hash)
  // format (unchanged, also used in links in the documentation): #widok=<view id> or #w=<layer ids>&s=<statuses>,
  // optionally followed by &u=<selected element id>
  function statusFromUrl(token) { return STATUSES.find((s) => STATUS_URL[s] === token); }

  function saveHash() {
    let hash;
    if (state.view) hash = '#widok=' + state.view;
    else {
      hash = '#w=' + D.layers.filter((l) => state.layers.has(l.id)).map((l) => l.id).join(',');
      const s = STATUSES.filter((x) => state.statuses.has(x));
      if (s.length !== STATUSES.length) hash += '&s=' + s.map((x) => STATUS_URL[x]).join(',');
    }
    if (state.selected) hash += '&u=' + encodeURIComponent(state.selected);
    if (location.hash === hash) return;
    try { history.replaceState(null, '', hash); } catch (err) { /* e.g. file:// restrictions */ }
  }

  function loadHash() {
    const p = new URLSearchParams(location.hash.replace(/^#/, ''));
    state.pendingSelection = p.get('u') && ELEMENTS.has(p.get('u')) ? p.get('u') : null;
    if (p.get('widok') && D.views.some((v) => v.id === p.get('widok'))) {
      setView(p.get('widok'), true);
      return true;
    }
    if (p.has('w')) {
      state.layers = new Set(p.get('w').split(',').filter((id) => LAYERS.has(id)));
      state.statuses = p.has('s') ? new Set(p.get('s').split(',').map(statusFromUrl).filter((s) => STATUSES.indexOf(s) >= 0)) : new Set(STATUSES);
      state.view = null;
      return true;
    }
    return false;
  }

  // ===================================================================== buttons and keyboard
  function bindTools() {
    document.getElementById('zoom-plus').addEventListener('click', () => zoomCenter(0.75));
    document.getElementById('zoom-minus').addEventListener('click', () => zoomCenter(1.33));
    document.getElementById('zoom-fit').addEventListener('click', () => animate(FULL));
    rulerButton.addEventListener('click', () => toggleRuler());
    document.getElementById('export-svg').addEventListener('click', exportSvg);
    document.getElementById('export-png').addEventListener('click', exportPng);
    document.getElementById('print-plan').addEventListener('click', () => { animate(FULL, 1); setTimeout(() => window.print(), 60); });
    document.getElementById('toggle-panel').addEventListener('click', () => document.body.classList.toggle('panel-hidden'));
    searchField.addEventListener('input', search);
    searchField.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        const first = results.querySelector('.result');
        if (first) first.click();
      }
    });

    document.addEventListener('keydown', (e) => {
      const target = e.target;
      if (target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA')) {
        if (e.key === 'Escape') target.blur();
        return;
      }
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key === '/') { e.preventDefault(); searchField.focus(); searchField.select(); }
      else if (e.key === '+' || e.key === '=') zoomCenter(0.75);
      else if (e.key === '-' || e.key === '_') zoomCenter(1.33);
      else if (e.key === 'f' || e.key === 'F') animate(FULL);
      else if (e.key === 'r' || e.key === 'R') toggleRuler();
      else if (e.key === 'Escape') {
        if (ruler.active) toggleRuler(false);
        else closeCard();
      }
    });

    if (window.matchMedia('(max-width: 900px)').matches) document.body.classList.add('panel-hidden');
  }

  // ===================================================================== start
  drawBase();
  D.furniture.forEach((pr) => drawPrimitive(pr, G.furniture));
  drawRooms();
  drawAnnotations();
  drawElements();
  buildPanel();
  bindTools();
  if (!loadHash()) setView(D.defaultView, true);
  setViewBox(Object.assign({}, FULL));
  apply();
  if (state.pendingSelection) goTo(state.pendingSelection);
  window.addEventListener('hashchange', () => {
    if (!loadHash()) return;
    apply();
    if (state.pendingSelection && state.pendingSelection !== state.selected) goTo(state.pendingSelection);
  });
})();
