/* Interactive Offline Knowledge Graph Explorer v2 (Obsidian / Gephi / yFiles inspired).
 *
 * Key architecture highlights:
 * - 100% Screen-Space Typography: ALL fonts (node labels, edge predicates, detail cards,
 *   cluster titles, tooltips, badges) render in CONSTANT screen pixels regardless of zoom!
 * - 4-Level Semantic Zoom (Level of Detail, LOD 0..3) for clutter-free readability:
 *     LOD 0 (< 50%):  Macro overview — soft cluster/community halos + hub-only labels, thin edges
 *     LOD 1 (50-90%): Navigation — colored nodes, arrows, collision-free node labels, hover edge labels
 *     LOD 2 (90-155%): Exploration — all non-overlapping node labels + degree pills + edge predicates
 *     LOD 3 (>= 155%): Inspection — rich yFiles-style detail cards (kind, scope, aliases, ↗/↙ counts)
 *                      and enriched edge badges (confirmed ✓/? + source)
 * - Greedy Screen-Space Label Collision Avoidance (zero overlapping text)
 * - Interactive Minimap navigator (click/drag to pan), Shortest Path BFS highlighter (Shift+Click),
 *   3 Color Modes (entity kind / privacy scope / detected community), 3 Layouts (Force / Ego / Cluster),
 *   mouse pan/zoom-to-cursor, 2-finger touch pinch-to-zoom, node drag & double-click pin, PNG export.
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

  const KIND_LABELS_PL = {
    person: "Osoba",
    place: "Miejsce",
    event: "Wydarzenie",
    object: "Obiekt",
    organization: "Instytucja",
    topic: "Temat",
  };

  const KIND_PLURAL_PL = {
    person: "Osoby",
    place: "Miejsca",
    event: "Wydarzenia",
    object: "Obiekty",
    organization: "Instytucje",
    topic: "Tematy",
  };

  const KIND_ICONS = {
    person: "P",
    place: "M",
    event: "W",
    object: "O",
    organization: "I",
    topic: "T",
  };

  const COMMUNITY_PALETTE = [
    "#38bdf8",
    "#10b981",
    "#f59e0b",
    "#a78bfa",
    "#f472b6",
    "#14b8a6",
    "#fb7185",
    "#60a5fa",
  ];

  const LOD_META = [
    { level: 0, short: "LOD 0: Makro", desc: "Klastry + główne huby", zoom: 0.38 },
    { level: 1, short: "LOD 1: Mapa", desc: "Węzły + kierunki relacji", zoom: 0.72 },
    { level: 2, short: "LOD 2: Relacje", desc: "Etykiety węzłów i predykatów", zoom: 1.18 },
    { level: 3, short: "LOD 3: Karty", desc: "Pełne karty (aliasy, zakresy, stopnie)", zoom: 1.85 },
  ];

  class LabelPlacer {
    constructor() {
      this.boxes = [];
    }
    clear() {
      this.boxes.length = 0;
    }
    canPlace(x, y, w, h, pad = 3) {
      const x1 = x - pad;
      const y1 = y - pad;
      const x2 = x + w + pad;
      const y2 = y + h + pad;
      for (let i = 0; i < this.boxes.length; i++) {
        const b = this.boxes[i];
        if (x1 < b.x2 && x2 > b.x1 && y1 < b.y2 && y2 > b.y1) return false;
      }
      return true;
    }
    reserve(x, y, w, h, pad = 3) {
      this.boxes.push({ x1: x - pad, y1: y - pad, x2: x + w + pad, y2: y + h + pad });
    }
    tryPlace(x, y, w, h, pad = 3) {
      if (!this.canPlace(x, y, w, h, pad)) return false;
      this.reserve(x, y, w, h, pad);
      return true;
    }
  }

  class KnowledgeGraphExplorer {
    constructor(canvas, opts = {}) {
      this.canvas = canvas;
      this.ctx = canvas.getContext("2d");
      this.onSelectNode = opts.onSelectNode || (() => {});
      this.onSelectEdge = opts.onSelectEdge || (() => {});
      this.onClearSelection = opts.onClearSelection || (() => {});
      this.onStatsChange = opts.onStatsChange || (() => {});
      this.onPathChange = opts.onPathChange || (() => {});

      this.nodes = [];
      this.edges = [];
      this.nodeById = new Map();
      this.adj = new Map(); // id -> Set<id>
      this.edgeAdj = new Map(); // id -> Array<{neighbor, edge}>

      // Camera transform: screen = world * scale + (tx, ty)
      this.cam = { tx: 0, ty: 0, scale: 1 };
      this._camAnim = null;

      // Visual & physics settings
      this.settings = {
        layout: "force", // 'force' | 'ego' | 'cluster'
        physics: true,
        repulsion: 5600,
        linkDist: 150,
        labelMode: "auto", // 'auto' (LOD) | 'always' | 'hover'
        lodOverride: "auto", // 'auto' | 0 | 1 | 2 | 3
        colorMode: "kind", // 'kind' | 'scope' | 'community'
        hideOrphans: false,
        hopDepth: 1, // 1 | 2
        showMinimap: true,
        hiddenKinds: new Set(),
      };

      // Interaction & path state
      this.alpha = 0;
      this.hoveredNode = null;
      this.hoveredEdge = null;
      this.selectedNode = null;
      this.selectedEdge = null;
      this.draggingNode = null;
      this._dragMoved = false;
      this._panStart = null;
      this._minimapDragging = false;
      this._minimapRect = null;
      this._minimapBounds = null;
      this._pointers = new Map();
      this._pinchPrev = null;
      this._lastClick = { time: 0, nodeId: null };
      this._cursorPt = { x: 0, y: 0 };
      this._placer = new LabelPlacer();

      // Shortest path state
      this.pathSourceId = null;
      this.pathTargetId = null;
      this.pathNodeIds = new Set();
      this.pathEdgeIds = new Set();
      this.pathSteps = [];

      this._rafId = null;
      this._destroyed = false;
      this._dirty = true;
      this._visCache = null;
      this._lastStatsSig = "";

      this._bindEvents();
      this._resizeObserver = new ResizeObserver(() => this.resize());
      this._resizeObserver.observe(this.canvas.parentElement || this.canvas);
      this._onVisibilityChange = () => {
        if (!document.hidden) this.wake();
      };
      document.addEventListener("visibilitychange", this._onVisibilityChange);
      this.resize();
      this.requestRender();
    }

    resize() {
      const parent = this.canvas.parentElement;
      if (!parent) return;
      const rect = parent.getBoundingClientRect();
      // Skip hidden containers (display:none tab/subtab -> 0x0 rect) to avoid pointless 320x320 churn
      if (rect.width < 1 || rect.height < 1) return;
      const w = Math.max(320, Math.floor(rect.width));
      const h = Math.max(320, Math.floor(rect.height));
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      if (this.canvas.width !== Math.floor(w * dpr) || this.canvas.height !== Math.floor(h * dpr)) {
        const hadSize = this.width && this.height;
        const oldW = this.width || w;
        const oldH = this.height || h;
        this.canvas.width = Math.floor(w * dpr);
        this.canvas.height = Math.floor(h * dpr);
        this.canvas.style.width = `${w}px`;
        this.canvas.style.height = `${h}px`;
        this.width = w;
        this.height = h;
        this.dpr = dpr;
        if (!hadSize || (this.cam.tx === 0 && this.cam.ty === 0)) {
          this.cam.tx = w / 2;
          this.cam.ty = h / 2;
        } else {
          // Keep current center anchored on container resize / fullscreen toggle
          this.cam.tx += (w - oldW) / 2;
          this.cam.ty += (h - oldH) / 2;
        }
      }
      this.requestRender();
    }

    getLodLevel() {
      if (this.settings.lodOverride !== "auto") {
        const n = Number(this.settings.lodOverride);
        if (n >= 0 && n <= 3) return n;
      }
      const s = this.cam.scale;
      if (s < 0.50) return 0;
      if (s < 0.90) return 1;
      if (s < 1.55) return 2;
      return 3;
    }

    jumpToLod(level) {
      const meta = LOD_META[Math.max(0, Math.min(3, Number(level) || 0))];
      const w = this.width || 600;
      const h = this.height || 420;
      const focus = this.selectedNode;
      let cx, cy;
      if (focus) {
        cx = focus.x;
        cy = focus.y;
      } else {
        const wc = this.screenToWorld(w / 2, h / 2);
        cx = wc.x;
        cy = wc.y;
      }
      const sc = meta.zoom;
      this.settings.lodOverride = "auto";
      this._camAnim = {
        from: { ...this.cam },
        to: { tx: w / 2 - cx * sc, ty: h / 2 - cy * sc, scale: sc },
        t0: performance.now(),
        dur: 300,
      };
      this._emitStats(true);
      this.requestRender();
    }

    _nodeColor(n) {
      if (this.settings.colorMode === "scope") {
        const sc = String(n.scope || "");
        if (sc.startsWith("PRIVATE:")) {
          const owner = sc.slice(8).toLowerCase();
          const adults = window.AlfredHousehold?.adultIds?.() || ["przemek", "marta"];
          const vaultCols = ["#f43f5e", "#c084fc", "#f59e0b", "#38bdf8", "#f472b6"];
          const idx = adults.indexOf(owner);
          return vaultCols[(idx >= 0 ? idx : 0) % vaultCols.length];
        }
        return "#10b981";
      }
      if (this.settings.colorMode === "community") {
        return COMMUNITY_PALETTE[(n.community || 0) % COMMUNITY_PALETTE.length];
      }
      return KIND_COLORS[n.kind] || "#94a3b8";
    }

    _computeCommunities() {
      // Connected components + lightweight synchronous label propagation
      const label = new Map();
      this.nodes.forEach((n, idx) => label.set(n.id, idx));
      for (let iter = 0; iter < 8; iter++) {
        let changed = false;
        for (const n of this.nodes) {
          const nbs = this.adj.get(n.id);
          if (!nbs || !nbs.size) continue;
          const counts = new Map();
          for (const nb of nbs) {
            const lb = label.get(nb);
            counts.set(lb, (counts.get(lb) || 0) + 1);
          }
          let bestLb = label.get(n.id);
          let bestCnt = -1;
          for (const [lb, cnt] of counts.entries()) {
            if (cnt > bestCnt || (cnt === bestCnt && lb < bestLb)) {
              bestCnt = cnt;
              bestLb = lb;
            }
          }
          if (bestLb !== label.get(n.id)) {
            label.set(n.id, bestLb);
            changed = true;
          }
        }
        if (!changed) break;
      }
      // Rank communities by descending size so largest gets color index 0
      const sizes = new Map();
      for (const lb of label.values()) sizes.set(lb, (sizes.get(lb) || 0) + 1);
      const ranked = Array.from(sizes.entries()).sort((a, b) => b[1] - a[1]);
      const remap = new Map();
      ranked.forEach(([lb], idx) => remap.set(lb, idx));
      for (const n of this.nodes) {
        n.community = remap.get(label.get(n.id)) || 0;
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
          community: 0,
          x: 0,
          y: 0,
          vx: 0,
          vy: 0,
          r: 14,
          pinned: false,
          _sx: 0,
          _sy: 0,
          _sr: 12,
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
            community: 0, x: 0, y: 0, vx: 0, vy: 0, r: 12, pinned: false, _sx: 0, _sy: 0, _sr: 10,
          });
        }
        if (!nodeMap.has(o)) {
          nodeMap.set(o, {
            id: o, entity_id: null, name: o, kind: "topic", aliases: [],
            scope: String(r.scope || "HOUSEHOLD"), degree: 0, inDegree: 0, outDegree: 0,
            community: 0, x: 0, y: 0, vx: 0, vy: 0, r: 12, pinned: false, _sx: 0, _sy: 0, _sr: 10,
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
      this.edgeAdj = new Map();
      for (const n of nodeMap.values()) {
        this.adj.set(n.id, new Set());
        this.edgeAdj.set(n.id, []);
      }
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
          this.edgeAdj.get(e.source).push({ neighbor: e.target, edge: e });
          if (e.source !== e.target) {
            this.edgeAdj.get(e.target).push({ neighbor: e.source, edge: e });
          }
        }
      }

      // Parallel edge curvature offsets (multiple relations between same pair never overlap)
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
          const step = 32;
          const mid = (grp.length - 1) / 2;
          grp.forEach((edge, i) => {
            const dir = edge.source < edge.target ? 1 : -1;
            edge.curveOffset = (i - mid) * step * dir;
          });
        }
      }

      const nodes = Array.from(nodeMap.values());
      const spread = Math.max(160, Math.sqrt(Math.max(1, nodes.length)) * 74);
      nodes.forEach((n, idx) => {
        n.r = Math.min(28, 10 + Math.sqrt(n.degree) * 4.4);
        const old = prevPos.get(n.id);
        if (old) {
          n.x = old.x;
          n.y = old.y;
          n.pinned = old.pinned;
        } else {
          const a = (2 * Math.PI * idx) / Math.max(1, nodes.length);
          const jitter = 0.74 + ((idx * 37) % 29) / 50;
          n.x = Math.cos(a) * spread * jitter;
          n.y = Math.sin(a) * spread * jitter;
        }
      });

      this.nodes = nodes;
      this.edges = rawEdges;
      this.nodeById = nodeMap;
      this._visCache = null;
      this._computeCommunities();

      this.selectedNode = prevSelectedId ? (nodeMap.get(prevSelectedId) || null) : null;
      this.selectedEdge = null;
      this.hoveredNode = null;
      this.hoveredEdge = null;
      this.clearPath(false);

      if (this.settings.layout === "force") {
        this.reheat(0.95);
        for (let i = 0; i < 60; i++) this._stepForce(0.85);
      } else {
        this.applyLayout(this.settings.layout);
      }
      this.fitToView(false);
      this._emitStats(true);
      this.requestRender();
    }

    _visibleNodesAndEdges() {
      if (this._visCache) return this._visCache;
      const hidden = this.settings.hiddenKinds;
      const hideOrph = this.settings.hideOrphans;
      const visNodes = this.nodes.filter((n) => {
        if (hidden.has(n.kind)) return false;
        if (hideOrph && n.degree === 0) return false;
        return true;
      });
      const visSet = new Set(visNodes.map((n) => n.id));
      const visEdges = this.edges.filter((e) => visSet.has(e.source) && visSet.has(e.target));
      this._visCache = { visNodes, visEdges, visSet };
      return this._visCache;
    }

    _emitStats(force = false) {
      const { visNodes, visEdges } = this._visibleNodesAndEdges();
      const lod = this.getLodLevel();
      const zoomPct = Math.round(this.cam.scale * 100);
      const sig = `${visNodes.length}:${visEdges.length}:${zoomPct}:${lod}:${this.pathNodeIds.size}`;
      if (!force && sig === this._lastStatsSig) return;
      this._lastStatsSig = sig;

      const hubs = [...visNodes].sort((a, b) => b.degree - a.degree).slice(0, 5).map((n) => n.name);
      const communities = new Set(visNodes.map((n) => n.community)).size;
      const orphans = visNodes.filter((n) => n.degree === 0).length;
      this.onStatsChange({
        totalNodes: this.nodes.length,
        totalEdges: this.edges.length,
        visibleNodes: visNodes.length,
        visibleEdges: visEdges.length,
        topHubs: hubs,
        communities,
        orphans,
        zoomPct,
        lodLevel: lod,
        lodMeta: LOD_META[lod],
        hasPath: this.pathNodeIds.size > 0,
      });
    }

    setSetting(key, val) {
      if (key === "toggleKind") {
        if (this.settings.hiddenKinds.has(val)) this.settings.hiddenKinds.delete(val);
        else this.settings.hiddenKinds.add(val);
        this._visCache = null;
      } else {
        this.settings[key] = val;
        if (key === "hideOrphans") this._visCache = null;
      }
      if (key === "layout") {
        this.applyLayout(val);
      } else if (key === "repulsion" || key === "linkDist" || (key === "physics" && val)) {
        this.reheat(0.75);
      }
      this._emitStats(true);
      this.requestRender();
    }

    reheat(amount = 0.85) {
      this.alpha = Math.max(this.alpha, amount);
      this.requestRender();
    }

    // --- Shortest Path Finder (BFS A -> B) ---

    findShortestPath(startId, endId) {
      if (!startId || !endId || !this.nodeById.has(startId) || !this.nodeById.has(endId)) {
        return null;
      }
      if (startId === endId) {
        this.clearPath(true);
        return null;
      }
      const prev = new Map([[startId, null]]);
      const q = [startId];
      let found = false;
      while (q.length && !found) {
        const cur = q.shift();
        for (const item of this.edgeAdj.get(cur) || []) {
          if (!prev.has(item.neighbor)) {
            prev.set(item.neighbor, { from: cur, edge: item.edge });
            if (item.neighbor === endId) {
              found = true;
              break;
            }
            q.push(item.neighbor);
          }
        }
      }
      if (!found) {
        this.clearPath(false);
        const info = { found: false, from: startId, to: endId, steps: [] };
        this.onPathChange(info);
        this._emitStats(true);
        return info;
      }

      const chain = [];
      let cur = endId;
      while (cur && prev.get(cur)) {
        const step = prev.get(cur);
        chain.push({ from: step.from, to: cur, edge: step.edge });
        cur = step.from;
      }
      chain.reverse();

      this.pathSourceId = startId;
      this.pathTargetId = endId;
      this.pathNodeIds = new Set([startId]);
      this.pathEdgeIds = new Set();
      for (const st of chain) {
        this.pathNodeIds.add(st.from);
        this.pathNodeIds.add(st.to);
        this.pathEdgeIds.add(st.edge.id);
      }
      this.pathSteps = chain;

      // Fit camera smoothly to the path nodes
      const pathNodes = Array.from(this.pathNodeIds).map((id) => this.nodeById.get(id)).filter(Boolean);
      this._fitNodes(pathNodes, true);

      const info = { found: true, from: startId, to: endId, hops: chain.length, steps: chain };
      this.onPathChange(info);
      this._emitStats(true);
      this.requestRender();
      return info;
    }

    clearPath(emit = true) {
      const had = this.pathNodeIds.size > 0;
      this.pathSourceId = null;
      this.pathTargetId = null;
      this.pathNodeIds.clear();
      this.pathEdgeIds.clear();
      this.pathSteps = [];
      if (had) this.requestRender();
      if (emit && had) {
        this.onPathChange(null);
        this._emitStats(true);
      }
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
          const radius = ringIdx === 1 ? 190 : (ringIdx === 2 ? 355 : 510);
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
          const gKey = this.settings.colorMode === "community" ? `c:${n.community}` : n.kind;
          if (!groups.has(gKey)) groups.set(gKey, []);
          groups.get(gKey).push(n);
        }
        const keys = Array.from(groups.keys());
        const outerR = keys.length <= 1 ? 0 : Math.max(225, keys.length * 48);
        keys.forEach((k, ki) => {
          const arr = groups.get(k).sort((a, b) => b.degree - a.degree);
          const ga = (2 * Math.PI * ki) / Math.max(1, keys.length) - Math.PI / 2;
          const gx = Math.cos(ga) * outerR;
          const gy = Math.sin(ga) * outerR;
          const innerR = arr.length <= 1 ? 0 : Math.max(60, Math.sqrt(arr.length) * 38);
          arr.forEach((n, i) => {
            const a = (2 * Math.PI * i) / arr.length;
            const ringScale = arr.length > 8 && i % 2 === 1 ? 0.56 : 1;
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
      const next = Math.max(0.18, Math.min(4.6, this.cam.scale * factor));
      const ratio = next / this.cam.scale;
      this.cam.tx = sx - (sx - this.cam.tx) * ratio;
      this.cam.ty = sy - (sy - this.cam.ty) * ratio;
      this.cam.scale = next;
      this._camAnim = null;
      this._emitStats();
      this.requestRender();
    }

    zoomByCenter(factor) {
      this.zoomAt(factor, (this.width || 600) / 2, (this.height || 420) / 2);
    }

    _fitNodes(nodesList, animate = true) {
      const w = this.width || 600;
      const h = this.height || 420;
      if (!nodesList || !nodesList.length) {
        this.cam = { tx: w / 2, ty: h / 2, scale: 1 };
        return;
      }
      let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
      for (const n of nodesList) {
        minX = Math.min(minX, n.x - n.r - 44);
        maxX = Math.max(maxX, n.x + n.r + 44);
        minY = Math.min(minY, n.y - n.r - 36);
        maxY = Math.max(maxY, n.y + n.r + 44);
      }
      const bw = Math.max(140, maxX - minX);
      const bh = Math.max(140, maxY - minY);
      const scale = Math.max(0.24, Math.min(1.65, Math.min((w - 72) / bw, (h - 72) / bh)));
      const cx = (minX + maxX) / 2;
      const cy = (minY + maxY) / 2;
      const target = { tx: w / 2 - cx * scale, ty: h / 2 - cy * scale, scale };
      if (!animate) {
        this.cam = target;
        this._camAnim = null;
      } else {
        this._camAnim = { from: { ...this.cam }, to: target, t0: performance.now(), dur: 320 };
      }
      this._emitStats(true);
      this.requestRender();
    }

    fitToView(animate = true) {
      const { visNodes } = this._visibleNodesAndEdges();
      this._fitNodes(visNodes, animate);
    }

    flyToNode(nodeId, targetScale = 1.45) {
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
      this.requestRender();
      return true;
    }

    flyToEdgeById(relationId) {
      const e = this.edges.find((x) => String(x.relation_id) === String(relationId));
      if (!e) return false;
      const u = this.nodeById.get(e.source);
      const v = this.nodeById.get(e.target);
      if (!u || !v) return false;
      this.selectedNode = null;
      this.selectedEdge = e;
      this._fitNodes([u, v], true);
      this.onSelectEdge(e);
      this.requestRender();
      return true;
    }

    selectNodeById(nodeId, emit = true) {
      const n = this.nodeById.get(nodeId) || null;
      this.selectedNode = n;
      this.selectedEdge = null;
      this.requestRender();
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
      this.requestRender();
      return this.selectedNode.pinned;
    }

    unpinAll() {
      for (const n of this.nodes) n.pinned = false;
      if (this.settings.layout === "force") this.reheat(0.8);
      else this.requestRender();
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
          const minDist = u.r + v.r + 28;
          if (d < minDist) f += (minDist - d) * 0.48;
          const fx = (dx / d) * f;
          const fy = (dy / d) * f;
          if (!u.pinned && u !== this.draggingNode) { u.vx += fx; u.vy += fy; }
          if (!v.pinned && v !== this.draggingNode) { v.vx -= fx; v.vy -= fy; }
        }
      }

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

      const grav = 0.017 * a;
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

    _edgeControlScreen(u, v, curveOffset) {
      const scaledOff = curveOffset * Math.pow(this.cam.scale, 0.82);
      if (u === v) {
        return { cx: u._sx + u._sr + 38, cy: u._sy - u._sr - 38 };
      }
      const mx = (u._sx + v._sx) / 2;
      const my = (u._sy + v._sy) / 2;
      if (!scaledOff) return { cx: mx, cy: my };
      const dx = v._sx - u._sx;
      const dy = v._sy - u._sy;
      const len = Math.sqrt(dx * dx + dy * dy) || 1;
      return { cx: mx - (dy / len) * scaledOff, cy: my + (dx / len) * scaledOff };
    }

    _hitTestNodeScreen(sx, sy) {
      const { visNodes } = this._visibleNodesAndEdges();
      for (let i = visNodes.length - 1; i >= 0; i--) {
        const n = visNodes[i];
        const dx = sx - n._sx;
        const dy = sy - n._sy;
        const hitR = Math.max(10, n._sr + 5);
        if (dx * dx + dy * dy <= hitR * hitR) return n;
      }
      return null;
    }

    _hitTestEdgeScreen(sx, sy) {
      const { visEdges } = this._visibleNodesAndEdges();
      const tol2 = 9 * 9;
      for (let i = visEdges.length - 1; i >= 0; i--) {
        const e = visEdges[i];
        const u = this.nodeById.get(e.source);
        const v = this.nodeById.get(e.target);
        if (!u || !v || u === v) continue;
        const { cx, cy } = this._edgeControlScreen(u, v, e.curveOffset);
        for (let t = 0.1; t <= 0.9; t += 0.1) {
          const mt = 1 - t;
          const px = mt * mt * u._sx + 2 * mt * t * cx + t * t * v._sx;
          const py = mt * mt * u._sy + 2 * mt * t * cy + t * t * v._sy;
          const dx = sx - px;
          const dy = sy - py;
          if (dx * dx + dy * dy <= tol2) return e;
        }
      }
      return null;
    }

    _inMinimap(sx, sy) {
      const r = this._minimapRect;
      if (!r || !this.settings.showMinimap) return false;
      return sx >= r.x && sx <= r.x + r.w && sy >= r.y && sy <= r.y + r.h;
    }

    _panFromMinimap(sx, sy) {
      const r = this._minimapRect;
      const b = this._minimapBounds;
      if (!r || !b) return;
      const rx = Math.max(0, Math.min(1, (sx - r.x - 6) / Math.max(1, r.w - 12)));
      const ry = Math.max(0, Math.min(1, (sy - r.y - 6) / Math.max(1, r.h - 12)));
      const wx = b.minX + rx * b.bw;
      const wy = b.minY + ry * b.bh;
      this.cam.tx = (this.width || 600) / 2 - wx * this.cam.scale;
      this.cam.ty = (this.height || 420) / 2 - wy * this.cam.scale;
      this._camAnim = null;
      this.requestRender();
    }

    _drawGrid(ctx, w, h) {
      const step = this.cam.scale < 0.45 ? 120 : (this.cam.scale > 1.8 ? 28 : 56);
      const pxStep = step * this.cam.scale;
      if (pxStep < 14) return;
      const ox = ((this.cam.tx % pxStep) + pxStep) % pxStep;
      const oy = ((this.cam.ty % pxStep) + pxStep) % pxStep;
      ctx.fillStyle = "rgba(148, 163, 184, 0.12)";
      for (let x = ox; x < w; x += pxStep) {
        for (let y = oy; y < h; y += pxStep) {
          ctx.fillRect(x, y, 1.3, 1.3);
        }
      }
    }

    _drawClusterHalos(ctx, visNodes, lod, focusSet) {
      // Show soft cluster hulls in LOD 0 (always) and subtle background zones in cluster layout
      if (lod > 0 && this.settings.layout !== "cluster") return;
      const groups = new Map();
      for (const n of visNodes) {
        let gKey, title, color;
        if (this.settings.colorMode === "community") {
          gKey = `c:${n.community}`;
          title = `Klaster #${n.community + 1}`;
          color = COMMUNITY_PALETTE[n.community % COMMUNITY_PALETTE.length];
        } else if (this.settings.colorMode === "scope") {
          gKey = `s:${n.scope}`;
          title = n.scope === "HOUSEHOLD" ? "Domowe (HOUSEHOLD)" : n.scope;
          color = this._nodeColor(n);
        } else {
          gKey = `k:${n.kind}`;
          title = KIND_PLURAL_PL[n.kind] || n.kind;
          color = KIND_COLORS[n.kind] || "#94a3b8";
        }
        if (!groups.has(gKey)) groups.set(gKey, { title, color, nodes: [] });
        groups.get(gKey).nodes.push(n);
      }

      const alphaBase = lod === 0 ? 0.10 : 0.055;
      for (const grp of groups.values()) {
        if (grp.nodes.length < 2) continue;
        let cx = 0, cy = 0;
        for (const n of grp.nodes) { cx += n._sx; cy += n._sy; }
        cx /= grp.nodes.length;
        cy /= grp.nodes.length;
        let maxR = 24;
        for (const n of grp.nodes) {
          const d = Math.hypot(n._sx - cx, n._sy - cy) + n._sr + 18;
          if (d > maxR) maxR = d;
        }
        // Only draw hull if cluster is reasonably coherent on screen
        if (maxR > Math.max(this.width, this.height) * 0.72) continue;

        ctx.save();
        ctx.globalAlpha = focusSet ? alphaBase * 0.45 : alphaBase;
        ctx.fillStyle = grp.color;
        ctx.beginPath();
        ctx.arc(cx, cy, maxR, 0, Math.PI * 2);
        ctx.fill();
        ctx.globalAlpha = focusSet ? 0.16 : 0.34;
        ctx.strokeStyle = grp.color;
        ctx.lineWidth = 1.25;
        ctx.setLineDash([6, 5]);
        ctx.stroke();
        ctx.setLineDash([]);

        // Cluster header badge in CONSTANT screen-space 11.5px font!
        const lbl = `${grp.title} (${grp.nodes.length})`;
        ctx.font = "700 11.5px Inter, system-ui, sans-serif";
        const tw = ctx.measureText(lbl).width;
        const bx = cx - tw / 2 - 7;
        const by = cy - maxR - 10;
        ctx.globalAlpha = focusSet ? 0.45 : 0.92;
        ctx.fillStyle = "rgba(8, 14, 28, 0.88)";
        this._roundRect(ctx, bx, by, tw + 14, 20, 999);
        ctx.fill();
        ctx.strokeStyle = grp.color;
        ctx.lineWidth = 1;
        ctx.stroke();
        ctx.fillStyle = grp.color;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(lbl, cx, by + 10);
        ctx.restore();
      }
    }

    _drawMinimap(ctx, w, h, visNodes, visEdges) {
      if (!this.settings.showMinimap || visNodes.length < 2 || w < 480 || h < 340) {
        this._minimapRect = null;
        return;
      }
      const mw = 152;
      const mh = 98;
      const mx = w - mw - 12;
      const my = h - mh - 42;
      this._minimapRect = { x: mx, y: my, w: mw, h: mh };

      let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
      for (const n of visNodes) {
        if (n.x < minX) minX = n.x;
        if (n.x > maxX) maxX = n.x;
        if (n.y < minY) minY = n.y;
        if (n.y > maxY) maxY = n.y;
      }
      const pad = 60;
      minX -= pad; maxX += pad; minY -= pad; maxY += pad;
      const bw = Math.max(100, maxX - minX);
      const bh = Math.max(100, maxY - minY);
      this._minimapBounds = { minX, minY, bw, bh };

      const mapX = (wx) => mx + 6 + ((wx - minX) / bw) * (mw - 12);
      const mapY = (wy) => my + 6 + ((wy - minY) / bh) * (mh - 12);

      ctx.save();
      ctx.fillStyle = "rgba(8, 14, 28, 0.84)";
      ctx.strokeStyle = "rgba(56, 189, 248, 0.28)";
      ctx.lineWidth = 1;
      this._roundRect(ctx, mx, my, mw, mh, 8);
      ctx.fill();
      ctx.stroke();

      ctx.beginPath();
      this._roundRect(ctx, mx + 2, my + 2, mw - 4, mh - 4, 6);
      ctx.clip();

      // Edges
      ctx.strokeStyle = "rgba(148, 163, 184, 0.25)";
      ctx.lineWidth = 0.7;
      ctx.beginPath();
      for (const e of visEdges) {
        const u = this.nodeById.get(e.source);
        const v = this.nodeById.get(e.target);
        if (!u || !v) continue;
        ctx.moveTo(mapX(u.x), mapY(u.y));
        ctx.lineTo(mapX(v.x), mapY(v.y));
      }
      ctx.stroke();

      // Nodes
      for (const n of visNodes) {
        const isSel = this.selectedNode && this.selectedNode.id === n.id;
        const onPath = this.pathNodeIds.has(n.id);
        ctx.fillStyle = onPath ? "#fbbf24" : (isSel ? "#ffffff" : this._nodeColor(n));
        ctx.beginPath();
        ctx.arc(mapX(n.x), mapY(n.y), isSel || onPath ? 3.0 : 1.9, 0, Math.PI * 2);
        ctx.fill();
      }

      // Current Viewport rectangle
      const tl = this.screenToWorld(0, 0);
      const br = this.screenToWorld(w, h);
      const vx1 = mapX(tl.x);
      const vy1 = mapY(tl.y);
      const vx2 = mapX(br.x);
      const vy2 = mapY(br.y);
      ctx.fillStyle = "rgba(56, 189, 248, 0.10)";
      ctx.strokeStyle = "rgba(56, 189, 248, 0.85)";
      ctx.lineWidth = 1.2;
      ctx.fillRect(vx1, vy1, Math.max(6, vx2 - vx1), Math.max(6, vy2 - vy1));
      ctx.strokeRect(vx1, vy1, Math.max(6, vx2 - vx1), Math.max(6, vy2 - vy1));
      ctx.restore();
    }

    _drawHoverTooltip(ctx, w, h, lod) {
      // Show crisp floating tooltip on hover in LOD 0/1/2 (when detail card isn't shown inline)
      if (!this.hoveredNode || this.draggingNode || lod >= 3) return;
      const n = this.hoveredNode;
      const col = this._nodeColor(n);
      const kindLbl = KIND_LABELS_PL[n.kind] || n.kind;
      const scopeLbl = n.scope === "HOUSEHOLD" ? "HOUSEHOLD" : `🔐 ${n.scope}`;
      const line1 = `${n.name}`;
      const line2 = `${kindLbl} • ${scopeLbl} • Połączeń: ${n.degree} (↗${n.outDegree} ↙${n.inDegree})`;
      const line3 = (n.aliases || []).length
        ? `Aliasy: ${n.aliases.slice(0, 4).join(", ")}`
        : "Klik = inspektor • Shift+klik = najkrótsza ścieżka • 2×klik = przypnij";

      ctx.save();
      ctx.font = "700 12px Inter, system-ui, sans-serif";
      const w1 = ctx.measureText(line1).width;
      ctx.font = "500 10.8px Inter, system-ui, sans-serif";
      const w2 = ctx.measureText(line2).width;
      ctx.font = "400 10px Inter, system-ui, sans-serif";
      const w3 = ctx.measureText(line3).width;

      const boxW = Math.min(320, Math.max(w1, w2, w3) + 22);
      const boxH = 58;
      let tx = n._sx + n._sr + 14;
      let ty = n._sy - boxH / 2;
      if (tx + boxW > w - 12) tx = n._sx - n._sr - boxW - 14;
      if (tx < 10) tx = 10;
      if (ty < 10) ty = 10;
      if (ty + boxH > h - 46) ty = h - boxH - 46;

      ctx.fillStyle = "rgba(8, 14, 28, 0.95)";
      ctx.strokeStyle = col;
      ctx.lineWidth = 1.25;
      this._roundRect(ctx, tx, ty, boxW, boxH, 8);
      ctx.fill();
      ctx.stroke();

      ctx.textAlign = "left";
      ctx.textBaseline = "top";
      ctx.font = "700 12px Inter, system-ui, sans-serif";
      ctx.fillStyle = "#ffffff";
      ctx.fillText(line1.length > 36 ? line1.slice(0, 35) + "…" : line1, tx + 10, ty + 8);

      ctx.font = "500 10.8px Inter, system-ui, sans-serif";
      ctx.fillStyle = "#bae6fd";
      ctx.fillText(line2, tx + 10, ty + 25);

      ctx.font = "400 10px Inter, system-ui, sans-serif";
      ctx.fillStyle = "#94a3b8";
      ctx.fillText(line3.length > 52 ? line3.slice(0, 51) + "…" : line3, tx + 10, ty + 41);
      ctx.restore();
    }

    _render() {
      const ctx = this.ctx;
      const w = this.width || 600;
      const h = this.height || 420;
      const dpr = this.dpr || 1;
      const nowMs = performance.now();

      // Smooth camera animation
      if (this._camAnim) {
        const p = Math.min(1, (nowMs - this._camAnim.t0) / this._camAnim.dur);
        const ease = 1 - Math.pow(1 - p, 3);
        this.cam.tx = this._camAnim.from.tx + (this._camAnim.to.tx - this._camAnim.from.tx) * ease;
        this.cam.ty = this._camAnim.from.ty + (this._camAnim.to.ty - this._camAnim.from.ty) * ease;
        this.cam.scale = this._camAnim.from.scale + (this._camAnim.to.scale - this._camAnim.from.scale) * ease;
        if (p >= 1) this._camAnim = null;
        this._emitStats();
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

      const lod = this.getLodLevel();
      const sc = this.cam.scale;
      // Sub-linear radius scaling: nodes spread apart faster than circles grow, creating clean space for labels & detail cards!
      const radFactor = Math.pow(sc, 0.72);
      for (const n of visNodes) {
        n._sx = n.x * sc + this.cam.tx;
        n._sy = n.y * sc + this.cam.ty;
        n._sr = Math.max(4.5, Math.min(32, n.r * radFactor));
      }

      const hasPath = this.pathNodeIds.size > 0;
      const focusNode = this.hoveredNode || this.selectedNode;
      const focusEdge = !focusNode ? (this.hoveredEdge || this.selectedEdge) : null;
      const focusSet = hasPath
        ? this.pathNodeIds
        : (focusNode
          ? this._neighborhoodSet(focusNode)
          : (focusEdge ? new Set([focusEdge.source, focusEdge.target]) : null));

      // 0. Macro Cluster Halos (LOD 0 & Cluster Layout)
      this._drawClusterHalos(ctx, visNodes, lod, focusSet);

      // 1. Draw Edges (100% screen-space lines & arrows — crisp at every zoom!)
      const edgeLabelQueue = [];
      for (const e of visEdges) {
        const u = this.nodeById.get(e.source);
        const v = this.nodeById.get(e.target);
        if (!u || !v) continue;

        // Viewport culling for speed
        const minEx = Math.min(u._sx, v._sx) - 60;
        const maxEx = Math.max(u._sx, v._sx) + 60;
        const minEy = Math.min(u._sy, v._sy) - 60;
        const maxEy = Math.max(u._sy, v._sy) + 60;
        if (maxEx < 0 || minEx > w || maxEy < 0 || minEy > h) continue;

        const isPathEdge = this.pathEdgeIds.has(e.id);
        const isDirectEdge =
          isPathEdge ||
          (focusEdge && focusEdge.id === e.id) ||
          (focusNode && (e.source === focusNode.id || e.target === focusNode.id));
        const inFocus = !focusSet || isPathEdge || (focusSet.has(e.source) && focusSet.has(e.target));
        const isVault = e.scope.startsWith("PRIVATE:");

        ctx.save();
        if (focusSet) {
          ctx.globalAlpha = isPathEdge ? 1.0 : (isDirectEdge ? 0.94 : (inFocus ? 0.52 : 0.07));
        } else {
          ctx.globalAlpha = lod === 0 ? 0.30 : (lod === 1 ? 0.56 : 0.68);
        }

        ctx.strokeStyle = isPathEdge
          ? "#fbbf24"
          : (isDirectEdge ? "#38bdf8" : (isVault ? "#f43f5e" : (e.confirmed ? "#60a5fa" : "#64748b")));
        ctx.lineWidth = isPathEdge ? 3.2 : (isDirectEdge ? 2.2 : (lod === 0 ? 1.0 : 1.35));

        if (isPathEdge) {
          ctx.setLineDash([8, 4]);
          ctx.lineDashOffset = -(nowMs / 45);
        } else if (!e.confirmed && !isDirectEdge && lod >= 1) {
          ctx.setLineDash([4, 3]);
        }

        const { cx, cy } = this._edgeControlScreen(u, v, e.curveOffset);
        ctx.beginPath();
        if (u === v) {
          ctx.arc(u._sx + u._sr * 0.9, u._sy - u._sr * 0.9, Math.max(10, u._sr * 0.85), 0, Math.PI * 2);
        } else {
          ctx.moveTo(u._sx, u._sy);
          ctx.quadraticCurveTo(cx, cy, v._sx, v._sy);
        }
        ctx.stroke();
        ctx.setLineDash([]);

        // Arrowheads (LOD >= 1, or active direct/path edge) — constant screen pixels!
        if (u !== v && (lod >= 1 || isDirectEdge || isPathEdge)) {
          const ang = Math.atan2(v._sy - cy, v._sx - cx);
          const tipX = v._sx - Math.cos(ang) * (v._sr + 2.5);
          const tipY = v._sy - Math.sin(ang) * (v._sr + 2.5);
          const aLen = isPathEdge ? 10 : (isDirectEdge ? 8.5 : 6.8);
          ctx.fillStyle = ctx.strokeStyle;
          ctx.beginPath();
          ctx.moveTo(tipX, tipY);
          ctx.lineTo(tipX - aLen * Math.cos(ang - 0.42), tipY - aLen * Math.sin(ang - 0.42));
          ctx.lineTo(tipX - aLen * Math.cos(ang + 0.42), tipY - aLen * Math.sin(ang + 0.42));
          ctx.closePath();
          ctx.fill();
        }
        ctx.restore();

        // Decide whether this edge wants a screen-space predicate label (drawn after nodes with collision check!)
        const wantEdgeLabel =
          e.predicate &&
          (isPathEdge ||
            isDirectEdge ||
            this.settings.labelMode === "always" ||
            (this.settings.labelMode === "auto" && lod >= 2 && inFocus));
        if (wantEdgeLabel) {
          const lx = u === v ? u._sx + u._sr * 1.8 : 0.25 * u._sx + 0.5 * cx + 0.25 * v._sx;
          const ly = u === v ? u._sy - u._sr * 1.9 : 0.25 * u._sy + 0.5 * cy + 0.25 * v._sy;
          edgeLabelQueue.push({
            e, lx, ly, isPathEdge, isDirectEdge, inFocus,
            priority: isPathEdge ? 100 : (isDirectEdge ? 80 : (e.confirmed ? 40 : 20)),
          });
        }
      }

      // 2. Draw Nodes (circles, glow, vault dashed ring, pin indicator, constant-size icon)
      this._placer.clear();
      for (const n of visNodes) {
        if (n._sx + n._sr < -40 || n._sx - n._sr > w + 40 || n._sy + n._sr < -40 || n._sy - n._sr > h + 40) {
          continue;
        }
        const col = this._nodeColor(n);
        const isSelected = this.selectedNode && this.selectedNode.id === n.id;
        const isHovered = this.hoveredNode && this.hoveredNode.id === n.id;
        const isPathNode = this.pathNodeIds.has(n.id);
        const inFocus = !focusSet || focusSet.has(n.id);
        const isVault = n.scope.startsWith("PRIVATE:");

        ctx.save();
        ctx.globalAlpha = inFocus ? 1.0 : 0.14;

        // Soft Obsidian glow for selected / hovered / shortest-path / major hubs
        if (isSelected || isHovered || isPathNode || (n.degree >= 4 && inFocus && lod >= 1)) {
          ctx.beginPath();
          ctx.arc(n._sx, n._sy, n._sr + (isSelected || isHovered || isPathNode ? 7 : 4), 0, Math.PI * 2);
          ctx.fillStyle = isPathNode ? "#fbbf24" : col;
          ctx.globalAlpha = isSelected || isHovered || isPathNode ? 0.28 : 0.12;
          ctx.fill();
          ctx.globalAlpha = inFocus ? 1.0 : 0.14;
        }

        // Main node circle
        ctx.beginPath();
        ctx.arc(n._sx, n._sy, n._sr, 0, Math.PI * 2);
        ctx.fillStyle = isSelected ? col : "#111b30";
        ctx.fill();
        ctx.lineWidth = isPathNode ? 3 : (isSelected || isHovered ? 2.8 : (lod === 0 ? 1.4 : 2));
        ctx.strokeStyle = isPathNode ? "#fbbf24" : col;
        ctx.stroke();

        // Subtle inner color fill for unselected nodes
        if (!isSelected && n._sr >= 6) {
          ctx.beginPath();
          ctx.arc(n._sx, n._sy, Math.max(1, n._sr - 1.5), 0, Math.PI * 2);
          ctx.fillStyle = col;
          ctx.globalAlpha = inFocus ? 0.24 : 0.05;
          ctx.fill();
          ctx.globalAlpha = inFocus ? 1.0 : 0.14;
        }

        // Vault dashed crimson outer ring (constant 4px screen offset!)
        if (isVault && (lod >= 1 || isSelected || isHovered)) {
          ctx.beginPath();
          ctx.setLineDash([3, 3]);
          ctx.arc(n._sx, n._sy, n._sr + 4, 0, Math.PI * 2);
          ctx.strokeStyle = "#f43f5e";
          ctx.lineWidth = 1.6;
          ctx.stroke();
          ctx.setLineDash([]);
        }

        // Pin indicator dot (constant 3.5px screen radius!)
        if (n.pinned && lod >= 1) {
          ctx.beginPath();
          ctx.arc(n._sx + n._sr * 0.72, n._sy - n._sr * 0.72, 3.5, 0, Math.PI * 2);
          ctx.fillStyle = "#fcd34d";
          ctx.fill();
        }

        // Constant screen-space icon letter inside circle (only when circle is big enough to fit 10px cleanly!)
        if (n._sr >= 10.5) {
          ctx.fillStyle = isSelected ? "#080e1c" : col;
          ctx.font = "700 10.5px Inter, system-ui, sans-serif";
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          ctx.fillText(KIND_ICONS[n.kind] || "•", n._sx, n._sy + 0.5);
        }

        // Reserve the node body box in the label placer so edge predicates don't sit on top of nodes
        this._placer.reserve(n._sx - n._sr, n._sy - n._sr, n._sr * 2, n._sr * 2, 2);
        ctx.restore();
      }

      // 3. Draw Node Labels & LOD 3 Detail Cards — 100% CONSTANT SCREEN-SPACE FONT SIZE!
      const sortedNodesForLabels = [...visNodes].sort((a, b) => {
        const pa = this._nodeLabelPriority(a, focusSet);
        const pb = this._nodeLabelPriority(b, focusSet);
        return pb - pa;
      });

      // Compute top-hub threshold for LOD 0
      const hubCutoff = sortedNodesForLabels.length > 6
        ? Math.max(2, sortedNodesForLabels[Math.min(5, sortedNodesForLabels.length - 1)].degree)
        : 1;

      for (const n of sortedNodesForLabels) {
        if (n._sx < -80 || n._sx > w + 80 || n._sy < -60 || n._sy > h + 60) continue;
        const isSelected = this.selectedNode && this.selectedNode.id === n.id;
        const isHovered = this.hoveredNode && this.hoveredNode.id === n.id;
        const isPathNode = this.pathNodeIds.has(n.id);
        const inFocus = !focusSet || focusSet.has(n.id);
        const forceShow = isSelected || isHovered || isPathNode;

        let wantLabel = false;
        if (forceShow) {
          wantLabel = true;
        } else if (this.settings.labelMode === "always") {
          wantLabel = true;
        } else if (this.settings.labelMode === "hover") {
          wantLabel = !!(focusSet && focusSet.has(n.id));
        } else {
          // Semantic Zoom (auto LOD 0..3)
          if (lod === 0) wantLabel = n.degree >= hubCutoff || !!(focusSet && focusSet.has(n.id));
          else if (lod === 1) wantLabel = inFocus && (n.degree >= 1 || !!(focusSet && focusSet.has(n.id)));
          else wantLabel = inFocus; // LOD 2 & LOD 3
        }
        if (!wantLabel) continue;

        const col = this._nodeColor(n);
        const showDetailCard =
          lod >= 3 &&
          this.settings.labelMode !== "hover" &&
          (inFocus || forceShow);

        if (showDetailCard) {
          // LOD 3: Rich yFiles Detail Card in CONSTANT screen-space pixels (12px title + 10px meta)
          this._drawNodeDetailCard(ctx, n, col, { isSelected, isHovered, isPathNode, inFocus, forceShow });
        } else {
          // LOD 0 / 1 / 2: Crisp CONSTANT 11.5px pill label (+ degree badge in LOD 2 for hubs)
          this._drawNodePillLabel(ctx, n, col, lod, { isSelected, isHovered, isPathNode, inFocus, forceShow });
        }
      }

      // 4. Draw Edge Predicate Labels — 100% CONSTANT 10.5px SCREEN-SPACE FONT with Collision Avoidance!
      edgeLabelQueue.sort((a, b) => b.priority - a.priority);
      for (const item of edgeLabelQueue) {
        const { e, lx, ly, isPathEdge, isDirectEdge, inFocus } = item;
        if (lx < -60 || lx > w + 60 || ly < -30 || ly > h + 30) continue;

        let lbl = e.predicate.length > 26 ? e.predicate.slice(0, 25) + "…" : e.predicate;
        if (lod >= 3 && (isDirectEdge || isPathEdge || inFocus)) {
          lbl = `${e.confirmed ? "✓ " : "? "}${lbl}`;
          if ((isDirectEdge || isPathEdge) && e.created_by) {
            lbl += ` · ${e.created_by}`;
          }
        }

        ctx.save();
        ctx.font = `${isPathEdge || isDirectEdge ? "600" : "500"} 10.5px Inter, system-ui, sans-serif`;
        const tw = ctx.measureText(lbl).width;
        const bw = tw + 12;
        const bh = 18;
        const bx = lx - bw / 2;
        const by = ly - bh / 2;

        const mustShow = isPathEdge || isDirectEdge;
        const placed = mustShow
          ? (this._placer.reserve(bx, by, bw, bh, 2), true)
          : this._placer.tryPlace(bx, by, bw, bh, 3);
        if (placed) {
          ctx.globalAlpha = isPathEdge ? 1.0 : (isDirectEdge ? 0.98 : (inFocus ? 0.90 : 0.35));
          ctx.fillStyle = isPathEdge ? "rgba(69, 26, 3, 0.94)" : "rgba(8, 14, 28, 0.90)";
          ctx.strokeStyle = isPathEdge
            ? "#fbbf24"
            : (isDirectEdge ? "rgba(56, 189, 248, 0.78)" : "rgba(71, 85, 105, 0.65)");
          ctx.lineWidth = isPathEdge ? 1.4 : 1;
          this._roundRect(ctx, bx, by, bw, bh, 5);
          ctx.fill();
          ctx.stroke();

          ctx.fillStyle = isPathEdge ? "#fef3c7" : (isDirectEdge ? "#e0f2fe" : "#cbd5e1");
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          ctx.fillText(lbl, lx, ly + 0.5);
        }
        ctx.restore();
      }

      // 5. Floating Hover Tooltip (in LOD 0/1/2) & Interactive Minimap
      this._drawHoverTooltip(ctx, w, h, lod);
      this._drawMinimap(ctx, w, h, visNodes, visEdges);

      ctx.restore();
    }

    _nodeLabelPriority(n, focusSet) {
      let p = n.degree;
      if (this.selectedNode && this.selectedNode.id === n.id) p += 10000;
      if (this.hoveredNode && this.hoveredNode.id === n.id) p += 9000;
      if (this.pathNodeIds.has(n.id)) p += 5000;
      if (focusSet && focusSet.has(n.id)) p += 500;
      return p;
    }

    _drawNodePillLabel(ctx, n, col, lod, st) {
      const short = n.name.length > 26 ? n.name.slice(0, 25) + "…" : n.name;
      const degSuffix = lod >= 2 && n.degree >= 2 ? ` · ${n.degree}` : "";
      const text = short + degSuffix;
      const fontSize = 11.5; // CONSTANT screen-space pixels!
      ctx.save();
      ctx.font = `${st.isSelected || st.isHovered || st.isPathNode ? "700" : "600"} ${fontSize}px Inter, system-ui, sans-serif`;
      const tw = ctx.measureText(text).width;
      const bw = tw + 11;
      const bh = 18;
      const bx = n._sx - bw / 2;
      const by = n._sy + n._sr + 5;

      const skipCollision = st.forceShow || this.settings.labelMode === "always";
      if (!skipCollision && !this._placer.tryPlace(bx, by, bw, bh, 3)) {
        ctx.restore();
        return;
      }
      if (skipCollision) this._placer.reserve(bx, by, bw, bh, 2);

      ctx.globalAlpha = st.inFocus || st.forceShow ? 0.96 : 0.22;
      ctx.fillStyle = st.isPathNode
        ? "rgba(69, 26, 3, 0.92)"
        : (st.isSelected || st.isHovered ? "rgba(15, 23, 42, 0.96)" : "rgba(8, 14, 28, 0.86)");
      this._roundRect(ctx, bx, by, bw, bh, 5);
      ctx.fill();

      if (st.isSelected || st.isHovered || st.isPathNode) {
        ctx.strokeStyle = st.isPathNode ? "#fbbf24" : col;
        ctx.lineWidth = 1.2;
        ctx.stroke();
      }

      ctx.fillStyle = st.isPathNode ? "#fef3c7" : (st.isSelected || st.isHovered ? "#ffffff" : "#e2e8f0");
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(text, n._sx, by + bh / 2 + 0.5);
      ctx.restore();
    }

    _drawNodeDetailCard(ctx, n, col, st) {
      const title = n.name.length > 26 ? n.name.slice(0, 25) + "…" : n.name;
      const kindLbl = KIND_LABELS_PL[n.kind] || n.kind;
      const isVault = n.scope.startsWith("PRIVATE:");
      const meta1 = `${kindLbl} • ↗${n.outDegree} ↙${n.inDegree}${isVault ? " • 🔐 Sejf" : ""}`;
      const hasAlias = (n.aliases || []).length > 0;
      const aliasStr = hasAlias ? `alias: ${n.aliases.slice(0, 3).join(", ")}` : "";
      const aliasTrim = aliasStr.length > 30 ? aliasStr.slice(0, 29) + "…" : aliasStr;

      // CONSTANT screen-space fonts: 12px title + 10px metadata
      ctx.save();
      ctx.font = "700 12px Inter, system-ui, sans-serif";
      const wTitle = ctx.measureText(title).width;
      ctx.font = "500 10px Inter, system-ui, sans-serif";
      const wMeta = ctx.measureText(meta1).width;
      const wAlias = hasAlias ? ctx.measureText(aliasTrim).width : 0;

      const cardW = Math.min(210, Math.max(106, Math.max(wTitle, wMeta, wAlias) + 18));
      const cardH = hasAlias ? 48 : 35;
      const bx = n._sx - cardW / 2;
      const by = n._sy + n._sr + 6;

      if (!st.forceShow && !this._placer.tryPlace(bx, by, cardW, cardH, 4)) {
        // Fallback to compact pill if card would overlap another card
        ctx.restore();
        this._drawNodePillLabel(ctx, n, col, 2, st);
        return;
      }
      if (st.forceShow) this._placer.reserve(bx, by, cardW, cardH, 3);

      ctx.globalAlpha = st.inFocus || st.forceShow ? 0.97 : 0.25;
      ctx.fillStyle = "rgba(11, 17, 32, 0.94)";
      ctx.strokeStyle = st.isPathNode ? "#fbbf24" : (isVault ? "#f43f5e" : (st.isSelected || st.isHovered ? col : "rgba(56, 189, 248, 0.35)"));
      ctx.lineWidth = st.isSelected || st.isHovered || st.isPathNode ? 1.5 : 1;
      this._roundRect(ctx, bx, by, cardW, cardH, 7);
      ctx.fill();
      ctx.stroke();

      // Colored top accent bar (2px)
      ctx.fillStyle = st.isPathNode ? "#fbbf24" : col;
      ctx.fillRect(bx + 6, by + 1, cardW - 12, 2);

      ctx.textAlign = "center";
      ctx.textBaseline = "top";
      ctx.font = "700 12px Inter, system-ui, sans-serif";
      ctx.fillStyle = "#ffffff";
      ctx.fillText(title, n._sx, by + 6);

      ctx.font = "500 10px Inter, system-ui, sans-serif";
      ctx.fillStyle = isVault ? "#fda4af" : "#93c5fd";
      ctx.fillText(meta1, n._sx, by + 21);

      if (hasAlias) {
        ctx.font = "400 10px Inter, system-ui, sans-serif";
        ctx.fillStyle = "#94a3b8";
        ctx.fillText(aliasTrim, n._sx, by + 34);
      }
      ctx.restore();
    }

    _roundRect(ctx, x, y, w, h, r) {
      const rr = Math.min(r, w / 2, h / 2);
      ctx.beginPath();
      ctx.moveTo(x + rr, y);
      ctx.arcTo(x + w, y, x + w, y + h, rr);
      ctx.arcTo(x + w, y + h, x, y + h, rr);
      ctx.arcTo(x, y + h, x, y, rr);
      ctx.arcTo(x, y, x + w, y, rr);
      ctx.closePath();
    }

    _isCanvasVisible() {
      if (this._destroyed || document.hidden) return false;
      if (!this.canvas || this.canvas.offsetParent === null) return false;
      return this.width > 0 && this.height > 0;
    }

    _needsContinuousLoop() {
      return (this.settings.physics && this.alpha > 0) || !!this._camAnim || this.pathEdgeIds.size > 0;
    }

    requestRender() {
      this._dirty = true;
      if (this._destroyed || this._rafId !== null) return;
      if (!this._isCanvasVisible()) return;
      this._rafId = requestAnimationFrame(() => this._tick());
    }

    wake() {
      this._dirty = true;
      this.resize();
      this.requestRender();
    }

    _tick() {
      this._rafId = null;
      if (!this._isCanvasVisible()) return;
      const keepGoing = this._needsContinuousLoop();
      if (!this._dirty && !keepGoing) return;
      this._dirty = false;
      this._render();
      if (this._dirty || this._needsContinuousLoop()) {
        this._rafId = requestAnimationFrame(() => this._tick());
      }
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
        this._cursorPt = pt;
        this._pointers.set(ev.pointerId, pt);
        this._camAnim = null;

        if (this._pointers.size === 1 && this._inMinimap(pt.x, pt.y)) {
          this._minimapDragging = true;
          this._panFromMinimap(pt.x, pt.y);
          c.style.cursor = "crosshair";
          return;
        }

        if (this._pointers.size === 2) {
          this.draggingNode = null;
          this._panStart = null;
          this._minimapDragging = false;
          const [p1, p2] = Array.from(this._pointers.values());
          this._pinchPrev = {
            dist: Math.hypot(p2.x - p1.x, p2.y - p1.y) || 1,
            cx: (p1.x + p2.x) / 2,
            cy: (p1.y + p2.y) / 2,
          };
          return;
        }

        const hitN = this._hitTestNodeScreen(pt.x, pt.y);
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
        this._cursorPt = pt;
        if (this._pointers.has(ev.pointerId)) {
          this._pointers.set(ev.pointerId, pt);
        }

        if (this._minimapDragging) {
          this._panFromMinimap(pt.x, pt.y);
          return;
        }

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
          if (Math.hypot(wpt.x - this.draggingNode.x, wpt.y - this.draggingNode.y) > 2 / Math.max(0.3, this.cam.scale)) {
            this._dragMoved = true;
          }
          this.draggingNode.x = wpt.x;
          this.draggingNode.y = wpt.y;
          this.draggingNode.vx = 0;
          this.draggingNode.vy = 0;
          if (this.settings.physics) this.reheat(0.35);
          else this.requestRender();
          return;
        }

        if (this._panStart) {
          const dx = pt.x - this._panStart.x;
          const dy = pt.y - this._panStart.y;
          if (Math.hypot(dx, dy) > 3) this._dragMoved = true;
          this.cam.tx = this._panStart.tx + dx;
          this.cam.ty = this._panStart.ty + dy;
          this.requestRender();
          return;
        }

        if (this._inMinimap(pt.x, pt.y)) {
          const changed = this.hoveredNode !== null || this.hoveredEdge !== null;
          this.hoveredNode = null;
          this.hoveredEdge = null;
          c.style.cursor = "crosshair";
          if (changed) this.requestRender();
          return;
        }

        const prevHn = this.hoveredNode;
        const prevHe = this.hoveredEdge;
        const hn = this._hitTestNodeScreen(pt.x, pt.y);
        const he = hn ? null : this._hitTestEdgeScreen(pt.x, pt.y);
        this.hoveredNode = hn;
        this.hoveredEdge = he;
        c.style.cursor = hn || he ? "pointer" : "grab";
        if (hn !== prevHn || he !== prevHe) this.requestRender();
      });

      c.addEventListener("pointerleave", () => {
        if (this.hoveredNode || this.hoveredEdge) {
          this.hoveredNode = null;
          this.hoveredEdge = null;
          this.requestRender();
        }
      });

      const endPointer = (ev) => {
        const pt = this._canvasXY(ev);
        this._pointers.delete(ev.pointerId);
        if (this._pointers.size < 2) this._pinchPrev = null;

        if (this._minimapDragging) {
          this._minimapDragging = false;
          c.style.cursor = "grab";
          return;
        }

        if (this.draggingNode) {
          const node = this.draggingNode;
          this.draggingNode = null;
          if (this._dragMoved && ev.shiftKey) {
            node.pinned = true;
          }
          if (this._dragMoved) {
            this.requestRender();
          }
          if (!this._dragMoved) {
            // Shift+Click on a second node computes shortest path from selectedNode -> node!
            if (ev.shiftKey && this.selectedNode && this.selectedNode.id !== node.id) {
              this.findShortestPath(this.selectedNode.id, node.id);
              c.style.cursor = "pointer";
              return;
            }
            const now = performance.now();
            if (this._lastClick.nodeId === node.id && now - this._lastClick.time < 340) {
              node.pinned = !node.pinned;
              this._lastClick = { time: 0, nodeId: null };
            } else {
              this._lastClick = { time: now, nodeId: node.id };
            }
            this.clearPath(true);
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
            const he = this._hitTestEdgeScreen(pt.x, pt.y);
            if (he) {
              this.clearPath(true);
              this.selectedNode = null;
              this.selectedEdge = he;
              this.onSelectEdge(he);
              this.requestRender();
            } else {
              const now = performance.now();
              if (this._lastClick.nodeId === "__bg__" && now - this._lastClick.time < 340) {
                this.fitToView(true);
                this._lastClick = { time: 0, nodeId: null };
              } else {
                this._lastClick = { time: now, nodeId: "__bg__" };
                this.clearPath(true);
                this.selectedNode = null;
                this.selectedEdge = null;
                this.onClearSelection();
                this.requestRender();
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
      if (this._onVisibilityChange) document.removeEventListener("visibilitychange", this._onVisibilityChange);
    }
  }

  global.KnowledgeGraphExplorer = KnowledgeGraphExplorer;
  global.KG_KIND_COLORS = KIND_COLORS;
  global.KG_LOD_META = LOD_META;
})(window);
