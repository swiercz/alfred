/* Interactive Offline Knowledge Graph Explorer (Obsidian Graph View / Gephi / yFiles inspired).
 * Features:
 * - HiDPI Canvas2D renderer with smooth mouse pan/zoom-to-cursor & multi-touch pinch-to-zoom
 * - Real-time Force-Directed physics (Coulomb repulsion, Hooke springs, collision, center gravity)
 * - Radial Ego-Graph (1-hop / 2-hop) and Type-Cluster layouts
 * - Degree-scaled nodes, vault scope rings, parallel multi-edge Bezier curves with directional arrows
 * - Obsidian-style neighborhood focus dimming on hover & selection + semantic zoom labels
 * - Live type legend filtering, orphan hiding, node pinning, smooth camera fly-to, fullscreen & PNG export
 */
"use strict";

(function (global) {
  const KIND_COLORS = {
    person: "#38bdf8",
    place: "#10b981",
    event: "#f59e0b",
    object: "#a78bfa",
    organization: "#14b8a6",
    topic: "#94a3b8",
  };

  const KIND_ICONS = {
    person: "P",
    place: "M",
    event: "W",
    object: "O",
    organization: "I",
    topic: "T",
  };

  class KnowledgeGraphExplorer {
    constructor(canvas, opts = {}) {
      this.canvas = canvas;
      this.ctx = canvas.getContext("2d");
      this.onSelectNode = opts.onSelectNode || (() => {});
      this.onSelectEdge = opts.onSelectEdge || (() => {});
      this.onClearSelection = opts.onClearSelection || (() => {});
      this.onStatsChange = opts.onStatsChange || (() => {});

      this.nodes = [];
      this.edges = [];
      this.nodeById = new Map();
      this.adj = new Map(); // id -> Set<id>

      // Camera transform: screen = world * scale + (tx, ty)
      this.cam = { tx: 0, ty: 0, scale: 1 };
      this._camAnim = null;

      // Visual & physics settings (Obsidian / Gephi controls)
      this.settings = {
        layout: "force", // 'force' | 'ego' | 'cluster'
        physics: true,
        repulsion: 5200,
        linkDist: 145,
        labelMode: "auto", // 'auto' | 'always' | 'hover'
        hideOrphans: false,
        hopDepth: 1, // 1 | 2
        hiddenKinds: new Set(),
      };

      // Interaction state
      this.alpha = 0;
      this.hoveredNode = null;
      this.hoveredEdge = null;
      this.selectedNode = null;
      this.selectedEdge = null;
      this.draggingNode = null;
      this._dragMoved = false;
      this._panStart = null;
      this._pointers = new Map();
      this._pinchPrev = null;
      this._lastClick = { time: 0, nodeId: null };
      this._rafId = null;
      this._destroyed = false;

      this._bindEvents();
      this._resizeObserver = new ResizeObserver(() => this.resize());
      this._resizeObserver.observe(this.canvas.parentElement || this.canvas);
      this.resize();
      this._startLoop();
    }

    resize() {
      const parent = this.canvas.parentElement;
      if (!parent) return;
      const rect = parent.getBoundingClientRect();
      const w = Math.max(320, Math.floor(rect.width));
      const h = Math.max(320, Math.floor(rect.height));
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      if (this.canvas.width !== Math.floor(w * dpr) || this.canvas.height !== Math.floor(h * dpr)) {
        this.canvas.width = Math.floor(w * dpr);
        this.canvas.height = Math.floor(h * dpr);
        this.canvas.style.width = `${w}px`;
        this.canvas.style.height = `${h}px`;
        this.width = w;
        this.height = h;
        this.dpr = dpr;
        if (this.cam.tx === 0 && this.cam.ty === 0) {
          this.cam.tx = w / 2;
          this.cam.ty = h / 2;
        }
      }
    }

    setData(entities, relations) {
      const prevPos = new Map();
      for (const n of this.nodes) {
        prevPos.set(n.id, { x: n.x, y: n.y, pinned: n.pinned });
      }
      const prevSelectedId = this.selectedNode ? this.selectedNode.id : null;

      const nodeMap = new Map();
      for (const e of entities || []) {
        const name = String(e.name || "").trim();
        if (!name) continue;
        nodeMap.set(name, {
          id: name,
          entity_id: e.entity_id ?? null,
          name,
          kind: String(e.kind || "topic"),
          aliases: Array.isArray(e.aliases) ? e.aliases : [],
          scope: String(e.scope || "HOUSEHOLD"),
          degree: 0,
          inDegree: 0,
          outDegree: 0,
          x: 0,
          y: 0,
          vx: 0,
          vy: 0,
          r: 14,
          pinned: false,
        });
      }

      const rawEdges = [];
      for (const r of relations || []) {
        const s = String(r.subject_name || "").trim();
        const o = String(r.object_name || "").trim();
        if (!s || !o) continue;
        if (!nodeMap.has(s)) {
          nodeMap.set(s, {
            id: s, entity_id: null, name: s, kind: "topic", aliases: [],
            scope: String(r.scope || "HOUSEHOLD"), degree: 0, inDegree: 0, outDegree: 0,
            x: 0, y: 0, vx: 0, vy: 0, r: 12, pinned: false,
          });
        }
        if (!nodeMap.has(o)) {
          nodeMap.set(o, {
            id: o, entity_id: null, name: o, kind: "topic", aliases: [],
            scope: String(r.scope || "HOUSEHOLD"), degree: 0, inDegree: 0, outDegree: 0,
            x: 0, y: 0, vx: 0, vy: 0, r: 12, pinned: false,
          });
        }
        rawEdges.push({
          id: r.relation_id != null ? `rel:${r.relation_id}` : `rel:${s}:${r.predicate}:${o}:${rawEdges.length}`,
          relation_id: r.relation_id ?? null,
          source: s,
          target: o,
          predicate: String(r.predicate || ""),
          scope: String(r.scope || "HOUSEHOLD"),
          confirmed: !!r.confirmed,
          created_by: String(r.created_by || ""),
          created_at: r.created_at || null,
          curveOffset: 0,
        });
      }

      // Compute degrees & adjacency
      this.adj = new Map();
      for (const n of nodeMap.values()) this.adj.set(n.id, new Set());
      for (const e of rawEdges) {
        const sn = nodeMap.get(e.source);
        const tn = nodeMap.get(e.target);
        if (sn && tn) {
          sn.outDegree += 1;
          sn.degree += 1;
          tn.inDegree += 1;
          tn.degree += 1;
          this.adj.get(e.source).add(e.target);
          this.adj.get(e.target).add(e.source);
        }
      }

      // Compute parallel edge curvature offsets so multiple relations between the same pair never overlap (yFiles)
      const pairGroups = new Map();
      for (const e of rawEdges) {
        const key = e.source < e.target ? `${e.source}\0${e.target}` : `${e.target}\0${e.source}`;
        if (!pairGroups.has(key)) pairGroups.set(key, []);
        pairGroups.get(key).push(e);
      }
      for (const grp of pairGroups.values()) {
        if (grp.length === 1) {
          grp[0].curveOffset = grp[0].source === grp[0].target ? 48 : 0;
        } else {
          const step = 30;
          const mid = (grp.length - 1) / 2;
          grp.forEach((edge, i) => {
            const dir = edge.source < edge.target ? 1 : -1;
            edge.curveOffset = (i - mid) * step * dir;
          });
        }
      }

      const nodes = Array.from(nodeMap.values());
      const spread = Math.max(140, Math.sqrt(Math.max(1, nodes.length)) * 68);
      nodes.forEach((n, idx) => {
        n.r = Math.min(30, 10 + Math.sqrt(n.degree) * 4.6);
        const old = prevPos.get(n.id);
        if (old) {
          n.x = old.x;
          n.y = old.y;
          n.pinned = old.pinned;
        } else {
          const a = (2 * Math.PI * idx) / Math.max(1, nodes.length);
          const jitter = 0.72 + ((idx * 37) % 29) / 50;
          n.x = Math.cos(a) * spread * jitter;
          n.y = Math.sin(a) * spread * jitter;
        }
      });

      this.nodes = nodes;
      this.edges = rawEdges;
      this.nodeById = nodeMap;
      this.selectedNode = prevSelectedId ? (nodeMap.get(prevSelectedId) || null) : null;
      this.selectedEdge = null;
      this.hoveredNode = null;
      this.hoveredEdge = null;

      if (this.settings.layout === "force") {
        this.reheat(0.95);
        // Warm-start physics so initial view already looks untangled
        for (let i = 0; i < 65; i++) this._stepForce(0.85);
      } else {
        this.applyLayout(this.settings.layout);
      }
      this.fitToView(false);
      this._emitStats();
    }

    _visibleNodesAndEdges() {
      const hidden = this.settings.hiddenKinds;
      const hideOrph = this.settings.hideOrphans;
      const visNodes = this.nodes.filter((n) => {
        if (hidden.has(n.kind)) return false;
        if (hideOrph && n.degree === 0) return false;
        return true;
      });
      const visSet = new Set(visNodes.map((n) => n.id));
      const visEdges = this.edges.filter((e) => visSet.has(e.source) && visSet.has(e.target));
      return { visNodes, visEdges, visSet };
    }

    _emitStats() {
      const { visNodes, visEdges } = this._visibleNodesAndEdges();
      const hubs = [...visNodes].sort((a, b) => b.degree - a.degree).slice(0, 3).map((n) => n.name);
      this.onStatsChange({
        totalNodes: this.nodes.length,
        totalEdges: this.edges.length,
        visibleNodes: visNodes.length,
        visibleEdges: visEdges.length,
        topHubs: hubs,
        zoomPct: Math.round(this.cam.scale * 100),
      });
    }

    setSetting(key, val) {
      if (key === "toggleKind") {
        if (this.settings.hiddenKinds.has(val)) this.settings.hiddenKinds.delete(val);
        else this.settings.hiddenKinds.add(val);
      } else {
        this.settings[key] = val;
      }
      if (key === "layout") {
        this.applyLayout(val);
      } else if (key === "repulsion" || key === "linkDist" || (key === "physics" && val)) {
        this.reheat(0.7);
      }
      this._emitStats();
    }

    reheat(amount = 0.85) {
      this.alpha = Math.max(this.alpha, amount);
    }

    applyLayout(mode, centerNodeId = null) {
      this.settings.layout = mode;
      const { visNodes } = this._visibleNodesAndEdges();
      if (!visNodes.length) return;

      if (mode === "force") {
        this.settings.physics = true;
        this.reheat(0.95);
        return;
      }

      // Non-force layouts pause continuous drift so geometry stays crisp
      this.settings.physics = false;
      this.alpha = 0;

      if (mode === "ego") {
        const root =
          (centerNodeId && this.nodeById.get(centerNodeId)) ||
          this.selectedNode ||
          [...visNodes].sort((a, b) => b.degree - a.degree)[0];
        if (!root) return;
        const dist = new Map([[root.id, 0]]);
        const q = [root.id];
        while (q.length) {
          const cur = q.shift();
          const d = dist.get(cur);
          for (const nb of this.adj.get(cur) || []) {
            if (!dist.has(nb)) {
              dist.set(nb, d + 1);
              q.push(nb);
            }
          }
        }
        const rings = new Map();
        for (const n of visNodes) {
          const d = dist.has(n.id) ? Math.min(dist.get(n.id), 3) : 3;
          if (!rings.has(d)) rings.set(d, []);
          rings.get(d).push(n);
        }
        root.x = 0;
        root.y = 0;
        root.vx = 0;
        root.vy = 0;
        for (const [ringIdx, arr] of rings.entries()) {
          if (ringIdx === 0) continue;
          const radius = ringIdx === 1 ? 185 : (ringIdx === 2 ? 340 : 480);
          arr.sort((a, b) => b.degree - a.degree);
          arr.forEach((n, i) => {
            const a = (2 * Math.PI * i) / arr.length - Math.PI / 2;
            n.x = Math.cos(a) * radius;
            n.y = Math.sin(a) * radius;
            n.vx = 0;
            n.vy = 0;
          });
        }
        this.selectNodeById(root.id, false);
        this.fitToView(true);
      } else if (mode === "cluster") {
        const groups = new Map();
        for (const n of visNodes) {
          if (!groups.has(n.kind)) groups.set(n.kind, []);
          groups.get(n.kind).push(n);
        }
        const kinds = Array.from(groups.keys());
        const outerR = kinds.length <= 1 ? 0 : Math.max(210, kinds.length * 46);
        kinds.forEach((k, ki) => {
          const arr = groups.get(k).sort((a, b) => b.degree - a.degree);
          const ga = (2 * Math.PI * ki) / Math.max(1, kinds.length) - Math.PI / 2;
          const gx = Math.cos(ga) * outerR;
          const gy = Math.sin(ga) * outerR;
          const innerR = arr.length <= 1 ? 0 : Math.max(55, Math.sqrt(arr.length) * 34);
          arr.forEach((n, i) => {
            const a = (2 * Math.PI * i) / arr.length;
            const ringScale = arr.length > 8 && i % 2 === 1 ? 0.58 : 1;
            n.x = gx + Math.cos(a) * innerR * ringScale;
            n.y = gy + Math.sin(a) * innerR * ringScale;
            n.vx = 0;
            n.vy = 0;
          });
        });
        this.fitToView(true);
      }
    }

    screenToWorld(sx, sy) {
      return {
        x: (sx - this.cam.tx) / this.cam.scale,
        y: (sy - this.cam.ty) / this.cam.scale,
      };
    }

    worldToScreen(wx, wy) {
      return {
        x: wx * this.cam.scale + this.cam.tx,
        y: wy * this.cam.scale + this.cam.ty,
      };
    }

    zoomAt(factor, sx, sy) {
      const next = Math.max(0.16, Math.min(4.8, this.cam.scale * factor));
      const ratio = next / this.cam.scale;
      this.cam.tx = sx - (sx - this.cam.tx) * ratio;
      this.cam.ty = sy - (sy - this.cam.ty) * ratio;
      this.cam.scale = next;
      this._camAnim = null;
      this._emitStats();
    }

    zoomByCenter(factor) {
      this.zoomAt(factor, (this.width || 600) / 2, (this.height || 400) / 2);
    }

    fitToView(animate = true) {
      const { visNodes } = this._visibleNodesAndEdges();
      const w = this.width || 600;
      const h = this.height || 420;
      if (!visNodes.length) {
        this.cam = { tx: w / 2, ty: h / 2, scale: 1 };
        return;
      }
      let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
      for (const n of visNodes) {
        minX = Math.min(minX, n.x - n.r - 36);
        maxX = Math.max(maxX, n.x + n.r + 36);
        minY = Math.min(minY, n.y - n.r - 30);
        maxY = Math.max(maxY, n.y + n.r + 36);
      }
      const bw = Math.max(120, maxX - minX);
      const bh = Math.max(120, maxY - minY);
      const scale = Math.max(0.22, Math.min(1.55, Math.min((w - 60) / bw, (h - 60) / bh)));
      const cx = (minX + maxX) / 2;
      const cy = (minY + maxY) / 2;
      const target = { tx: w / 2 - cx * scale, ty: h / 2 - cy * scale, scale };
      if (!animate) {
        this.cam = target;
        this._camAnim = null;
      } else {
        this._camAnim = { from: { ...this.cam }, to: target, t0: performance.now(), dur: 320 };
      }
      this._emitStats();
    }

    flyToNode(nodeId, targetScale = 1.35) {
      const n = this.nodeById.get(nodeId);
      if (!n) return false;
      const w = this.width || 600;
      const h = this.height || 420;
      const sc = Math.max(this.cam.scale, Math.min(2.2, targetScale));
      this._camAnim = {
        from: { ...this.cam },
        to: { tx: w / 2 - n.x * sc, ty: h / 2 - n.y * sc, scale: sc },
        t0: performance.now(),
        dur: 340,
      };
      this.selectNodeById(n.id, true);
      return true;
    }

    selectNodeById(nodeId, emit = true) {
      const n = this.nodeById.get(nodeId) || null;
      this.selectedNode = n;
      this.selectedEdge = null;
      if (emit) {
        if (n) {
          const rels = this.edges.filter((e) => e.source === n.id || e.target === n.id);
          const nbs = Array.from(this.adj.get(n.id) || []).map((id) => this.nodeById.get(id)).filter(Boolean);
          this.onSelectNode(n, nbs, rels);
        } else {
          this.onClearSelection();
        }
      }
    }

    togglePinSelected() {
      if (!this.selectedNode) return false;
      this.selectedNode.pinned = !this.selectedNode.pinned;
      return this.selectedNode.pinned;
    }

    unpinAll() {
      for (const n of this.nodes) n.pinned = false;
      if (this.settings.layout === "force") this.reheat(0.8);
    }

    exportPngDataUrl() {
      return this.canvas.toDataURL("image/png");
    }

    _neighborhoodSet(focusNode) {
      if (!focusNode) return null;
      const set = new Set([focusNode.id]);
      const depth = this.settings.hopDepth || 1;
      let frontier = [focusNode.id];
      for (let step = 0; step < depth; step++) {
        const next = [];
        for (const id of frontier) {
          for (const nb of this.adj.get(id) || []) {
            if (!set.has(nb)) {
              set.add(nb);
              next.push(nb);
            }
          }
        }
        frontier = next;
      }
      return set;
    }

    _stepForce(alphaOverride = null) {
      const a = alphaOverride !== null ? alphaOverride : this.alpha;
      if (a <= 0.008) return;
      const { visNodes, visEdges } = this._visibleNodesAndEdges();
      const N = visNodes.length;
      if (!N) return;

      const rep = this.settings.repulsion;
      const idealLen = this.settings.linkDist;

      // Pairwise Coulomb repulsion + soft collision separation
      for (let i = 0; i < N; i++) {
        const u = visNodes[i];
        for (let j = i + 1; j < N; j++) {
          const v = visNodes[j];
          let dx = u.x - v.x;
          let dy = u.y - v.y;
          let d2 = dx * dx + dy * dy;
          if (d2 < 1) {
            dx = (Math.random() - 0.5) * 2;
            dy = (Math.random() - 0.5) * 2;
            d2 = dx * dx + dy * dy + 0.1;
          }
          const d = Math.sqrt(d2);
          let f = (rep / d2) * a;
          const minDist = u.r + v.r + 22;
          if (d < minDist) f += (minDist - d) * 0.45;
          const fx = (dx / d) * f;
          const fy = (dy / d) * f;
          if (!u.pinned && u !== this.draggingNode) { u.vx += fx; u.vy += fy; }
          if (!v.pinned && v !== this.draggingNode) { v.vx -= fx; v.vy -= fy; }
        }
      }

      // Hooke spring forces along edges
      for (const e of visEdges) {
        const u = this.nodeById.get(e.source);
        const v = this.nodeById.get(e.target);
        if (!u || !v || u === v) continue;
        const dx = v.x - u.x;
        const dy = v.y - u.y;
        const d = Math.sqrt(dx * dx + dy * dy) || 1;
        const diff = d - idealLen;
        const k = 0.042 * a;
        const fx = (dx / d) * diff * k;
        const fy = (dy / d) * diff * k;
        if (!u.pinned && u !== this.draggingNode) { u.vx += fx; u.vy += fy; }
        if (!v.pinned && v !== this.draggingNode) { v.vx -= fx; v.vy -= fy; }
      }

      // Gentle center gravity + velocity integration with damping
      const grav = 0.018 * a;
      for (const n of visNodes) {
        if (n.pinned || n === this.draggingNode) {
          n.vx = 0;
          n.vy = 0;
          continue;
        }
        n.vx = (n.vx - n.x * grav) * 0.80;
        n.vy = (n.vy - n.y * grav) * 0.80;
        const speed = Math.sqrt(n.vx * n.vx + n.vy * n.vy);
        if (speed > 26) {
          n.vx = (n.vx / speed) * 26;
          n.vy = (n.vy / speed) * 26;
        }
        n.x += n.vx;
        n.y += n.vy;
      }

      if (alphaOverride === null) {
        this.alpha *= 0.975;
        if (this.alpha < 0.01) this.alpha = 0;
      }
    }

    _edgeControlPoint(u, v, curveOffset) {
      if (u === v) {
        return { cx: u.x + u.r + 42, cy: u.y - u.r - 42 };
      }
      const mx = (u.x + v.x) / 2;
      const my = (u.y + v.y) / 2;
      if (!curveOffset) return { cx: mx, cy: my };
      const dx = v.x - u.x;
      const dy = v.y - u.y;
      const len = Math.sqrt(dx * dx + dy * dy) || 1;
      return { cx: mx - (dy / len) * curveOffset, cy: my + (dx / len) * curveOffset };
    }

    _hitTestNode(wx, wy) {
      const { visNodes } = this._visibleNodesAndEdges();
      for (let i = visNodes.length - 1; i >= 0; i--) {
        const n = visNodes[i];
        const dx = wx - n.x;
        const dy = wy - n.y;
        const hitR = n.r + Math.max(4, 5 / this.cam.scale);
        if (dx * dx + dy * dy <= hitR * hitR) return n;
      }
      return null;
    }

    _hitTestEdge(wx, wy) {
      const { visEdges } = this._visibleNodesAndEdges();
      const tol = Math.max(7, 8 / this.cam.scale);
      const tol2 = tol * tol;
      for (let i = visEdges.length - 1; i >= 0; i--) {
        const e = visEdges[i];
        const u = this.nodeById.get(e.source);
        const v = this.nodeById.get(e.target);
        if (!u || !v || u === v) continue;
        const { cx, cy } = this._edgeControlPoint(u, v, e.curveOffset);
        // Sample 10 points along quadratic Bezier for accurate curved-edge hit testing
        for (let t = 0.1; t <= 0.9; t += 0.1) {
          const mt = 1 - t;
          const px = mt * mt * u.x + 2 * mt * t * cx + t * t * v.x;
          const py = mt * mt * u.y + 2 * mt * t * cy + t * t * v.y;
          const dx = wx - px;
          const dy = wy - py;
          if (dx * dx + dy * dy <= tol2) return e;
        }
      }
      return null;
    }

    _drawGrid(ctx, w, h) {
      const step = this.cam.scale < 0.45 ? 100 : (this.cam.scale > 1.8 ? 25 : 50);
      const pxStep = step * this.cam.scale;
      if (pxStep < 14) return;
      const ox = ((this.cam.tx % pxStep) + pxStep) % pxStep;
      const oy = ((this.cam.ty % pxStep) + pxStep) % pxStep;
      ctx.fillStyle = "rgba(148, 163, 184, 0.14)";
      for (let x = ox; x < w; x += pxStep) {
        for (let y = oy; y < h; y += pxStep) {
          ctx.fillRect(x, y, 1.4, 1.4);
        }
      }
    }

    _render() {
      const ctx = this.ctx;
      const w = this.width || 600;
      const h = this.height || 420;
      const dpr = this.dpr || 1;

      // Smooth camera animation
      if (this._camAnim) {
        const p = Math.min(1, (performance.now() - this._camAnim.t0) / this._camAnim.dur);
        const ease = 1 - Math.pow(1 - p, 3);
        this.cam.tx = this._camAnim.from.tx + (this._camAnim.to.tx - this._camAnim.from.tx) * ease;
        this.cam.ty = this._camAnim.from.ty + (this._camAnim.to.ty - this._camAnim.from.ty) * ease;
        this.cam.scale = this._camAnim.from.scale + (this._camAnim.to.scale - this._camAnim.from.scale) * ease;
        if (p >= 1) {
          this._camAnim = null;
          this._emitStats();
        }
      }

      if (this.settings.physics && this.alpha > 0) {
        this._stepForce();
      }

      ctx.save();
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.fillStyle = "#080e1c";
      ctx.fillRect(0, 0, w, h);
      this._drawGrid(ctx, w, h);

      const { visNodes, visEdges } = this._visibleNodesAndEdges();
      if (!visNodes.length) {
        ctx.fillStyle = "#94a3b8";
        ctx.font = "13px Inter, system-ui, sans-serif";
        ctx.textAlign = "center";
        ctx.fillText("Graf Wiedzy jest pusty lub wszystkie typy są odfiltrowane.", w / 2, h / 2);
        ctx.restore();
        return;
      }

      const focusNode = this.hoveredNode || this.selectedNode;
      const focusEdge = !focusNode ? (this.hoveredEdge || this.selectedEdge) : null;
      const focusSet = focusNode
        ? this._neighborhoodSet(focusNode)
        : (focusEdge ? new Set([focusEdge.source, focusEdge.target]) : null);

      ctx.translate(this.cam.tx, this.cam.ty);
      ctx.scale(this.cam.scale, this.cam.scale);

      // 1. Draw Edges (curved Bezier + directional arrowheads + predicate pills)
      for (const e of visEdges) {
        const u = this.nodeById.get(e.source);
        const v = this.nodeById.get(e.target);
        if (!u || !v) continue;

        const isDirectEdge =
          (focusEdge && focusEdge.id === e.id) ||
          (focusNode && (e.source === focusNode.id || e.target === focusNode.id));
        const inFocus = !focusSet || (focusSet.has(e.source) && focusSet.has(e.target));
        const isVault = e.scope.startsWith("PRIVATE:");

        ctx.save();
        ctx.globalAlpha = focusSet ? (isDirectEdge ? 0.96 : (inFocus ? 0.55 : 0.08)) : 0.62;
        ctx.strokeStyle = isDirectEdge
          ? "#38bdf8"
          : (isVault ? "#f43f5e" : (e.confirmed ? "#60a5fa" : "#64748b"));
        ctx.lineWidth = (isDirectEdge ? 2.4 : 1.35) / Math.sqrt(Math.max(0.5, this.cam.scale));
        if (!e.confirmed && !isDirectEdge) ctx.setLineDash([4, 3]);

        const { cx, cy } = this._edgeControlPoint(u, v, e.curveOffset);
        ctx.beginPath();
        if (u === v) {
          ctx.arc(u.x + u.r * 0.9, u.y - u.r * 0.9, u.r * 0.85, 0, Math.PI * 2);
        } else {
          ctx.moveTo(u.x, u.y);
          ctx.quadraticCurveTo(cx, cy, v.x, v.y);
        }
        ctx.stroke();
        ctx.setLineDash([]);

        // Arrowhead positioned right at target node border
        if (u !== v) {
          const ang = Math.atan2(v.y - cy, v.x - cx);
          const tipX = v.x - Math.cos(ang) * (v.r + 3);
          const tipY = v.y - Math.sin(ang) * (v.r + 3);
          const aLen = isDirectEdge ? 9 : 7;
          ctx.fillStyle = ctx.strokeStyle;
          ctx.beginPath();
          ctx.moveTo(tipX, tipY);
          ctx.lineTo(tipX - aLen * Math.cos(ang - 0.42), tipY - aLen * Math.sin(ang - 0.42));
          ctx.lineTo(tipX - aLen * Math.cos(ang + 0.42), tipY - aLen * Math.sin(ang + 0.42));
          ctx.closePath();
          ctx.fill();
        }

        // Predicate label pill (Semantic Zoom + Obsidian hover/selection visibility)
        const showEdgeLabel =
          e.predicate &&
          (this.settings.labelMode === "always" ||
            isDirectEdge ||
            (this.settings.labelMode === "auto" && this.cam.scale >= 1.05 && inFocus));
        if (showEdgeLabel) {
          const lx = u === v ? u.x + u.r * 1.8 : 0.25 * u.x + 0.5 * cx + 0.25 * v.x;
          const ly = u === v ? u.y - u.r * 1.9 : 0.25 * u.y + 0.5 * cy + 0.25 * v.y;
          const lbl = e.predicate.length > 26 ? e.predicate.slice(0, 25) + "…" : e.predicate;
          ctx.font = "500 10.5px Inter, system-ui, sans-serif";
          const tw = ctx.measureText(lbl).width;
          ctx.fillStyle = "rgba(8, 14, 28, 0.88)";
          ctx.strokeStyle = isDirectEdge ? "rgba(56, 189, 248, 0.7)" : "rgba(71, 85, 105, 0.65)";
          ctx.lineWidth = 1;
          this._roundRect(ctx, lx - tw / 2 - 5, ly - 8, tw + 10, 16, 4);
          ctx.fill();
          ctx.stroke();
          ctx.fillStyle = isDirectEdge ? "#e0f2fe" : "#cbd5e1";
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          ctx.fillText(lbl, lx, ly);
        }
        ctx.restore();
      }

      // 2. Draw Nodes (degree-sized circles, Obsidian glow, vault ring, pin marker, crisp labels)
      for (const n of visNodes) {
        const col = KIND_COLORS[n.kind] || "#94a3b8";
        const isSelected = this.selectedNode && this.selectedNode.id === n.id;
        const isHovered = this.hoveredNode && this.hoveredNode.id === n.id;
        const inFocus = !focusSet || focusSet.has(n.id);
        const isVault = n.scope.startsWith("PRIVATE:");

        ctx.save();
        ctx.globalAlpha = inFocus ? 1.0 : 0.14;

        // Soft Obsidian glow for selected / hovered / major hubs
        if (isSelected || isHovered || (n.degree >= 4 && inFocus)) {
          ctx.beginPath();
          ctx.arc(n.x, n.y, n.r + (isSelected || isHovered ? 7 : 4), 0, Math.PI * 2);
          ctx.fillStyle = col;
          ctx.globalAlpha = isSelected || isHovered ? 0.26 : 0.12;
          ctx.fill();
          ctx.globalAlpha = inFocus ? 1.0 : 0.14;
        }

        // Main node circle
        ctx.beginPath();
        ctx.arc(n.x, n.y, n.r, 0, Math.PI * 2);
        ctx.fillStyle = isSelected ? col : "#111b30";
        ctx.fill();
        ctx.lineWidth = isSelected || isHovered ? 3 : 2;
        ctx.strokeStyle = col;
        ctx.stroke();

        // Subtle inner color tint for unselected nodes
        if (!isSelected) {
          ctx.beginPath();
          ctx.arc(n.x, n.y, n.r - 1.5, 0, Math.PI * 2);
          ctx.fillStyle = col;
          ctx.globalAlpha = inFocus ? 0.22 : 0.05;
          ctx.fill();
          ctx.globalAlpha = inFocus ? 1.0 : 0.14;
        }

        // Vault dashed crimson outer ring for PRIVATE:* entities
        if (isVault) {
          ctx.beginPath();
          ctx.setLineDash([3, 3]);
          ctx.arc(n.x, n.y, n.r + 4.5, 0, Math.PI * 2);
          ctx.strokeStyle = "#f43f5e";
          ctx.lineWidth = 1.6;
          ctx.stroke();
          ctx.setLineDash([]);
        }

        // Pin indicator dot
        if (n.pinned) {
          ctx.beginPath();
          ctx.arc(n.x + n.r * 0.72, n.y - n.r * 0.72, 3.8, 0, Math.PI * 2);
          ctx.fillStyle = "#fcd34d";
          ctx.fill();
        }

        // Kind initial inside circle
        ctx.fillStyle = isSelected ? "#080e1c" : col;
        ctx.font = `700 ${Math.max(9, Math.round(n.r * 0.66))}px Inter, system-ui, sans-serif`;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(KIND_ICONS[n.kind] || "•", n.x, n.y + 0.5);

        // Node name label (Semantic Zoom)
        const showLabel =
          this.settings.labelMode === "always" ||
          isSelected ||
          isHovered ||
          (focusSet && focusSet.has(n.id)) ||
          (this.settings.labelMode === "auto" && (this.cam.scale >= 0.62 || n.degree >= 2));
        if (showLabel) {
          const short = n.name.length > 26 ? n.name.slice(0, 25) + "…" : n.name;
          ctx.font = `${isSelected || isHovered ? "700" : "600"} 11.5px Inter, system-ui, sans-serif`;
          const tw = ctx.measureText(short).width;
          const ly = n.y + n.r + 12;
          ctx.fillStyle = "rgba(8, 14, 28, 0.82)";
          this._roundRect(ctx, n.x - tw / 2 - 4, ly - 7.5, tw + 8, 15, 4);
          ctx.fill();
          ctx.fillStyle = isSelected || isHovered ? "#ffffff" : "#e2e8f0";
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          ctx.fillText(short, n.x, ly);
        }
        ctx.restore();
      }

      ctx.restore();
    }

    _roundRect(ctx, x, y, w, h, r) {
      ctx.beginPath();
      ctx.moveTo(x + r, y);
      ctx.arcTo(x + w, y, x + w, y + h, r);
      ctx.arcTo(x + w, y + h, x, y + h, r);
      ctx.arcTo(x, y + h, x, y, r);
      ctx.arcTo(x, y, x + w, y, r);
      ctx.closePath();
    }

    _startLoop() {
      const tick = () => {
        if (this._destroyed) return;
        this._render();
        this._rafId = requestAnimationFrame(tick);
      };
      this._rafId = requestAnimationFrame(tick);
    }

    _canvasXY(ev) {
      const rect = this.canvas.getBoundingClientRect();
      return { x: ev.clientX - rect.left, y: ev.clientY - rect.top };
    }

    _bindEvents() {
      const c = this.canvas;
      c.style.touchAction = "none";

      c.addEventListener("wheel", (ev) => {
        ev.preventDefault();
        const pt = this._canvasXY(ev);
        const factor = Math.exp(-ev.deltaY * 0.0014);
        this.zoomAt(factor, pt.x, pt.y);
      }, { passive: false });

      c.addEventListener("pointerdown", (ev) => {
        c.setPointerCapture(ev.pointerId);
        const pt = this._canvasXY(ev);
        this._pointers.set(ev.pointerId, pt);
        this._camAnim = null;

        if (this._pointers.size === 2) {
          // Switch cleanly to 2-finger pinch-to-zoom + pan
          this.draggingNode = null;
          this._panStart = null;
          const [p1, p2] = Array.from(this._pointers.values());
          this._pinchPrev = {
            dist: Math.hypot(p2.x - p1.x, p2.y - p1.y) || 1,
            cx: (p1.x + p2.x) / 2,
            cy: (p1.y + p2.y) / 2,
          };
          return;
        }

        const wpt = this.screenToWorld(pt.x, pt.y);
        const hitN = this._hitTestNode(wpt.x, wpt.y);
        this._dragMoved = false;
        if (hitN) {
          this.draggingNode = hitN;
          c.style.cursor = "grabbing";
        } else {
          this._panStart = { x: pt.x, y: pt.y, tx: this.cam.tx, ty: this.cam.ty };
          c.style.cursor = "grabbing";
        }
      });

      c.addEventListener("pointermove", (ev) => {
        const pt = this._canvasXY(ev);
        if (this._pointers.has(ev.pointerId)) {
          this._pointers.set(ev.pointerId, pt);
        }

        // 2-finger pinch zoom & pan on touch screens
        if (this._pointers.size === 2 && this._pinchPrev) {
          const [p1, p2] = Array.from(this._pointers.values());
          const dist = Math.hypot(p2.x - p1.x, p2.y - p1.y) || 1;
          const cx = (p1.x + p2.x) / 2;
          const cy = (p1.y + p2.y) / 2;
          this.cam.tx += cx - this._pinchPrev.cx;
          this.cam.ty += cy - this._pinchPrev.cy;
          this.zoomAt(dist / this._pinchPrev.dist, cx, cy);
          this._pinchPrev = { dist, cx, cy };
          return;
        }

        if (this.draggingNode) {
          const wpt = this.screenToWorld(pt.x, pt.y);
          if (Math.hypot(wpt.x - this.draggingNode.x, wpt.y - this.draggingNode.y) > 2) {
            this._dragMoved = true;
          }
          this.draggingNode.x = wpt.x;
          this.draggingNode.y = wpt.y;
          this.draggingNode.vx = 0;
          this.draggingNode.vy = 0;
          if (this.settings.physics) this.reheat(0.35);
          return;
        }

        if (this._panStart) {
          const dx = pt.x - this._panStart.x;
          const dy = pt.y - this._panStart.y;
          if (Math.hypot(dx, dy) > 3) this._dragMoved = true;
          this.cam.tx = this._panStart.tx + dx;
          this.cam.ty = this._panStart.ty + dy;
          return;
        }

        // Hover hit-test
        const wpt = this.screenToWorld(pt.x, pt.y);
        const hn = this._hitTestNode(wpt.x, wpt.y);
        this.hoveredNode = hn;
        this.hoveredEdge = hn ? null : this._hitTestEdge(wpt.x, wpt.y);
        c.style.cursor = hn || this.hoveredEdge ? "pointer" : "grab";
      });

      const endPointer = (ev) => {
        const pt = this._canvasXY(ev);
        this._pointers.delete(ev.pointerId);
        if (this._pointers.size < 2) this._pinchPrev = null;

        if (this.draggingNode) {
          const node = this.draggingNode;
          this.draggingNode = null;
          if (this._dragMoved && ev.shiftKey) {
            node.pinned = true;
          }
          if (!this._dragMoved) {
            const now = performance.now();
            if (this._lastClick.nodeId === node.id && now - this._lastClick.time < 340) {
              // Double-click node -> toggle pin (Shift+dblclick -> Ego-graph)
              node.pinned = !node.pinned;
              this._lastClick = { time: 0, nodeId: null };
            } else {
              this._lastClick = { time: now, nodeId: node.id };
            }
            this.selectNodeById(node.id, true);
          }
          c.style.cursor = "pointer";
          return;
        }

        if (this._panStart) {
          const wasClick = !this._dragMoved;
          this._panStart = null;
          c.style.cursor = "grab";
          if (wasClick) {
            const wpt = this.screenToWorld(pt.x, pt.y);
            const he = this._hitTestEdge(wpt.x, wpt.y);
            if (he) {
              this.selectedNode = null;
              this.selectedEdge = he;
              this.onSelectEdge(he);
            } else {
              const now = performance.now();
              if (this._lastClick.nodeId === "__bg__" && now - this._lastClick.time < 340) {
                this.fitToView(true);
                this._lastClick = { time: 0, nodeId: null };
              } else {
                this._lastClick = { time: now, nodeId: "__bg__" };
                this.selectedNode = null;
                this.selectedEdge = null;
                this.onClearSelection();
              }
            }
          }
        }
      };

      c.addEventListener("pointerup", endPointer);
      c.addEventListener("pointercancel", endPointer);
    }

    destroy() {
      this._destroyed = true;
      if (this._rafId) cancelAnimationFrame(this._rafId);
      if (this._resizeObserver) this._resizeObserver.disconnect();
    }
  }

  global.KnowledgeGraphExplorer = KnowledgeGraphExplorer;
  global.KG_KIND_COLORS = KIND_COLORS;
})(window);
