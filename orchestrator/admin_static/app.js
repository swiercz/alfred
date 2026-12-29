/* Alfred Admin Console & Full-Flow Chat SPA (100% offline, zero external CDNs) */
"use strict";

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

const TAB_TITLES = {
  home: "Pulpit Alfreda — Najważniejsze informacje",
  chat: "Czat i Nasłuch — Pełny Flow Produkcyjny & Inspektor Debug",
  proactive: "Dzień i Proaktywność — Tryb Domu, Strefy Audio, Spotkania & Signal",
  shopping: "Lista Zakupów — Dedykowana Pamięć (shopping) & Tablica Signal",
  expenses: "Wydatki i Budżet — Zakupy, Opłaty, Pojazdy & Skaner Dokumentów",
  memory: "Wiedza i Pamięć — Skrzynka, Przeglądarka L1–L3, Graf KG, Dreaming & RAG",
  persons: "Ludzie i Głos — Katalog Osób, Odkrywanie, Biometria WAV & Osoba#",
  sentiment: "Analiza Sentymentu — Dom (L1), Czaty 1:1 Domowników, Grupy & Raporty",
  bridges: "Komunikatory — WhatsApp, Messenger, Signal, Zakresy & Backfill",
  calendars: "Kalendarze — Google Calendar (R/W) i ICS (prywatne, służbowy, wspólny)",
  accounts: "Połączone konta — Sklepy, E-Paragony i Media (Lidl, Biedronka, Rossmann, myORLEN)",
  system: "System i Administracja — Telemetria, Modele/STT/TTS/MCP, Kolejki, .env, Audyt & Usuwanie",
};

const SECTION_SUBTABS = {
  proactive: ["today", "zones", "places", "sim"],
  shopping: ["list", "pantry", "analytics"],
  expenses: ["overview", "add", "single", "recurring", "vehicles", "utilities"],
  memory: ["inbox", "browser", "kg", "dreaming", "rag"],
  persons: ["directory", "discovery", "voiceprints", "clusters", "quality"],
  sentiment: ["dashboard", "threads", "settings"],
  bridges: ["accounts", "scopes", "backfill", "signal"],
  calendars: ["sources", "accounts", "events"],
  accounts: ["list", "connect", "import"],
  system: ["telemetry", "models", "mcp_router", "jobs", "agents", "config", "backup", "logs", "audit", "cleanup"],
};
const activeSubtabs = {};

function resolveTabAlias(rawTab, rawSub = null) {
  const t = String(rawTab || "home").trim();
  const s = rawSub ? String(rawSub).trim() : null;
  if (t === "kg") return ["memory", "kg"];
  if (t === "biometrics") {
    const bioMap = {
      profiles: "voiceprints",
      voiceprints: "voiceprints",
      clusters: "clusters",
      inbox: "clusters",
      l1: "clusters",
      matrix: "quality",
      quality: "quality",
    };
    return ["persons", bioMap[s] || "voiceprints"];
  }
  if (t === "overview") {
    if (s === "zones") return ["proactive", "zones"];
    if (s === "models") return ["system", "models"];
    return ["system", "telemetry"];
  }
  if (t === "config") {
    if (s === "tts" || s === "stt") return ["system", "models"];
    if (s === "backup") return ["system", "backup"];
    return ["system", "config"];
  }
  if (t === "backup") return ["system", "backup"];
  if (t === "agents") return ["system", "agents"];
  if (t === "logs") return ["system", "logs"];
  if (t === "mcp" || t === "router") return ["system", "mcp_router"];
  if (t === "stt") return ["system", "models"];
  if (t === "calendar") return ["calendars", s];
  if (t === "expenses" && s === "ereceipts") return ["accounts", "list"];
  if (t === "ereceipts" || t === "connected-accounts") return ["accounts", s || "list"];
  if (t === "audit") return ["system", "audit"];
  if (t === "cleanup") return ["system", "cleanup"];
  return [TAB_TITLES[t] ? t : "home", s];
}

const CHAT_HISTORY_KEY = "alfred_admin_chat_history_v1";
const CHAT_PREFS_KEY = "alfred_admin_chat_prefs_v1";
const CHAT_HISTORY_LIMIT = 100;

let activeTab = "home";
let debugModeEnabled = false;
let loadedAssetVersion = document.documentElement?.dataset?.assetVersion || null;
let jobsFastPollTimer = null;
let jobsPollInFlight = false;
let headerPingInFlight = false;
let lastHeaderPingMs = 0;
let dreamingPollInFlight = false;
let backfillPollInFlight = false;
let sentimentPollInFlight = false;
let chatHistoryRendered = false;
const TRACKED_JOB_POST_PREFIXES = [
  "/api/sentiment/summary",
  "/api/sentiment/backfill",
  "/api/sentiment/thread/override",
  "/api/sentiment/record/override",
  "/api/dreaming/",
  "/api/bridges/backfill",
  "/api/bridges/compress",
  "/api/bridges/whatsapp/import",
  "/api/bridges/messenger/import",
  "/api/bridges/reclassify-scopes",
  "/api/bridges/deduplicate",
  "/api/bridges/repair-timestamps",
  "/api/bridges/backfill-media-urls",
  "/api/memory/backfill-embeddings",
  "/api/memory/reclassify",
  "/api/memory/wipe-all",
  "/api/system/smoke-test",
  "/api/system/wipe-all-databases",
  "/api/proactive/briefing",
  "/api/persons/remap-messages",
  "/api/audio/biometrics/rebuild",
  "/api/docker/restart",
  "/api/memory/inbox/hygiene/run",
  "/api/system/schedule/trigger",
  "/api/expenses/ereceipts/sync",
  "/api/expenses/ereceipts/import",
  "/api/shopping/classifier/train-gemini",
  "/api/shopping/classifier/reclassify-local",
  "/api/safety/undo",
];
let waPollTimer = null;
let fbPollTimer = null;
let sigPollTimer = null;
let pairModalState = null; // { platform: 'whatsapp'|'messenger'|'signal', user: 'przemek'|'marta', mode: 'qr'|'phone'|'cookies', initialSigCount: 0 }
let dreamingPollTimer = null;
let backfillPollTimer = null;
let sentimentPollTimer = null;
let sentimentActiveCat = "all";
let sentimentActiveView = "threads";
let sentimentCustomDatesOpen = false;
let sentimentCatCountsCache = { key: "", map: {} };
let sentimentHeaderSortOverride = "";
let sentimentLastOverview = null;
let sentimentBackfillTargetsCache = [];
let sentimentSearchAbort = null;
let sentimentOverviewAbort = null;
let sentimentSearchState = { offset: 0, limit: 40, totalMatched: 0, hasMore: false, rows: [] };
let sentimentEditCtx = null; // { target: 'thread'|'record', threadKey, sentimentId, label, score, arc, emotions, manualOverride, manualNote }
const sentimentRowCache = { threads: new Map(), records: new Map() };
let logAutoTailTimer = null;
let dockerLogsRawCache = "";
let browseSelectedIds = new Set();
let browseSearchTimer = null;
let cmdPaletteItems = [];
let cmdPaletteIdx = 0;
let kgCache = { entities: [], relations: [] };
let kgExplorer = null;
let kgActiveSubtab = "entities";
let bridgeChatsCache = [];
let bridgeIgnoredCache = [];
let ignoreModalCtx = null;
let backfillCatalogAll = [];
let backfillCatalogFiltered = [];
let backfillSelPlatform = "";
let backfillSelectedKeys = new Set();
let backfillJobRunning = false;
let visibilityPresetsCache = null;
let browseRowsCache = {};
let reclState = null;
let editItemState = null;
let cleanupActiveSubtab = "selective";
let personsCache = [];
let contactsCache = [];
let biometricsCache = null;
let bioActiveSubtab = "profiles";
let bioInboxCache = [];
let bioL1Cache = [];
let signalChatOverviewCache = null;
const pendingSttRefines = new Map(); // refine_job_id -> { rowEl, ts, kind: 'transcript'|'user', wakePrefix: '' }
let sttRefinePollTimer = null;
let lastBiometricSpeaker = null; // last confident biometric person_id (e.g. 'przemek')
let pendingVoiceBiometrics = null; // { text, speaker, biometrics } from push-to-talk when autosend is off
let vpModalState = null; // { personId, displayName, phraseIdx }
let vpActiveRec = null; // active 16 kHz recorder handle for modal enroll or verify

// ---------------------------------------------------------------------------
// Voice Audio Queue (Gapless Web Audio API Piper TTS Playback + Barge-In Stop)
// ---------------------------------------------------------------------------
const audioQueue = {
  items: [],
  playing: false,
  ctx: null,
  currentSrc: null,
  onIdle: null,
  onStart: null,
  unlock() {
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return;
      if (!this.ctx) this.ctx = new AC();
      if (this.ctx.state === "suspended") this.ctx.resume().catch(() => {});
    } catch {}
  },
  enqueueBase64Wav(wavB64) {
    if (!wavB64) return;
    this.items.push(wavB64);
    if (!this.playing) this._next();
  },
  async _next() {
    if (!this.items.length) {
      const wasPlaying = this.playing;
      this.playing = false;
      const stopBtn = $("#btn-chat-stop-audio");
      if (stopBtn) stopBtn.classList.add("hidden");
      if (wasPlaying && typeof this.onIdle === "function") {
        try { this.onIdle(false); } catch {}
      }
      return;
    }
    const starting = !this.playing;
    this.playing = true;
    const stopBtn = $("#btn-chat-stop-audio");
    if (stopBtn) stopBtn.classList.remove("hidden");
    if (starting && typeof this.onStart === "function") {
      try { this.onStart(); } catch {}
    }
    const b64 = this.items.shift();
    try {
      const bin = atob(b64);
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);

      this.unlock();
      if (this.ctx) {
        if (this.ctx.state === "suspended") await this.ctx.resume().catch(() => {});
        const audioBuf = await this.ctx.decodeAudioData(bytes.buffer.slice(0));
        if (!this.playing) return;
        const src = this.ctx.createBufferSource();
        src.buffer = audioBuf;
        src.connect(this.ctx.destination);
        this.currentSrc = src;
        src.onended = () => {
          if (this.currentSrc === src) this.currentSrc = null;
          if (this.playing) this._next();
        };
        src.start(0);
      } else {
        const url = URL.createObjectURL(new Blob([bytes], { type: "audio/wav" }));
        const el = new Audio(url);
        this.currentSrc = el;
        const done = () => {
          URL.revokeObjectURL(url);
          if (this.currentSrc === el) this.currentSrc = null;
          if (this.playing) this._next();
        };
        el.onended = done;
        el.onerror = done;
        await el.play();
      }
    } catch (err) {
      showToast(`Błąd odtwarzania audio: ${err.message}`, true);
      if (this.playing) this._next();
    }
  },
  stop() {
    const wasPlaying = this.playing || this.items.length > 0;
    this.items = [];
    this.playing = false;
    if (this.currentSrc) {
      try {
        if (typeof this.currentSrc.stop === "function") this.currentSrc.stop();
        else if (typeof this.currentSrc.pause === "function") this.currentSrc.pause();
      } catch {}
      this.currentSrc = null;
    }
    const stopBtn = $("#btn-chat-stop-audio");
    if (stopBtn) stopBtn.classList.add("hidden");
    if (wasPlaying && typeof this.onIdle === "function") {
      try { this.onIdle(true); } catch {}
    }
  },
};

// Active SSE AbortController for instant voice/button barge-in
let currentChatAbort = null;

// Microphone Recorder State (MediaRecorder -> local Parakeet PL STT)
let micRecorder = null;
let micStream = null;
let micChunks = [];
let micTimer = null;
let micStartMs = 0;
let micAudioCtx = null;
let micRafId = null;
let micCancelled = false;

function esc(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function isoDayKey(val) {
  if (!val) return "";
  const s = String(val).trim();
  if (/^\d{4}-\d{2}-\d{2}$/.test(s)) return s;
  try {
    const d = new Date(s);
    if (Number.isNaN(d.getTime())) return s.slice(0, 10);
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  } catch {
    return s.slice(0, 10);
  }
}

function getAppLocale() {
  const docLang = (document.documentElement && document.documentElement.lang || "").trim();
  if (docLang) {
    if (docLang.toLowerCase() === "pl") return "pl-PL";
    return docLang;
  }
  return (typeof navigator !== "undefined" && navigator.language && navigator.language.trim()) || "pl-PL";
}

function fmtDateOnly(val) {
  if (!val) return "—";
  const s = String(val).trim();
  const loc = getAppLocale();
  const bare = s.match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (bare) {
    const dLocal = new Date(Number(bare[1]), Number(bare[2]) - 1, Number(bare[3]), 12, 0, 0);
    if (!Number.isNaN(dLocal.getTime())) {
      try {
        return dLocal.toLocaleDateString(loc, { day: "2-digit", month: "2-digit", year: "numeric" });
      } catch {
        return `${bare[3]}.${bare[2]}.${bare[1]}`;
      }
    }
    return `${bare[3]}.${bare[2]}.${bare[1]}`;
  }
  try {
    const d = new Date(s);
    if (Number.isNaN(d.getTime())) return s;
    return d.toLocaleDateString(loc, { day: "2-digit", month: "2-digit", year: "numeric" });
  } catch {
    return s;
  }
}

function fmtMonthOnly(val) {
  if (!val) return "—";
  const s = String(val).trim();
  const m = s.match(/^(\d{4})-(\d{2})$/);
  if (!m) return s;
  const d = new Date(Number(m[1]), Number(m[2]) - 1, 1, 12, 0, 0);
  if (Number.isNaN(d.getTime())) return s;
  try {
    return d.toLocaleDateString(getAppLocale(), { month: "long", year: "numeric" });
  } catch {
    return `${m[2]}.${m[1]}`;
  }
}

window.getAppLocale = getAppLocale;
window.fmtDateOnly = fmtDateOnly;
window.fmtMonthOnly = fmtMonthOnly;

function factDateSourceMeta(src) {
  const s = String(src || "created").toLowerCase();
  if (s === "semantic") {
    return { label: "z treści", badge: "🗓️ z treści", cls: "pill-purple", title: "Data wyliczona semantycznie z treści faktu względem daty źródła" };
  }
  if (s === "source") {
    return { label: "ze źródła", badge: "💬 ze źródła", cls: "pill-blue", title: "Oryginalna data wypowiedzi lub wiadomości źródłowej" };
  }
  if (s === "manual") {
    return { label: "ręczna", badge: "✏️ ręczna", cls: "pill-ok", title: "Data ustawiona ręcznie w panelu admina" };
  }
  return { label: "dodano", badge: "🕒 dodano", cls: "pill-muted", title: "Data zapisu w bazie (brak wcześniejszej daty źródłowej)" };
}

function factDateBadgeHtml(src) {
  const m = factDateSourceMeta(src);
  return `<span class="pill ${m.cls}" title="${esc(m.title)}">${m.badge}</span>`;
}

function fmtTime(iso) {
  if (!iso) return "—";
  if (typeof iso === "string" && /^\d{4}-\d{2}-\d{2}$/.test(iso.trim())) {
    return fmtDateOnly(iso);
  }
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    return d.toLocaleString(getAppLocale(), { dateStyle: "short", timeStyle: "medium" });
  } catch {
    return String(iso);
  }
}
window.fmtTime = fmtTime;

function showToast(msg, isErr = false) {
  const stack = $("#toast-stack");
  if (stack) {
    const item = document.createElement("div");
    item.className = `toast-item ${isErr ? "toast-err" : "toast-ok"}`;
    item.innerHTML = `<span class="toast-msg">${esc(msg)}</span><button type="button" class="toast-close" aria-label="Zamknij powiadomienie">✕</button>`;
    const remove = () => {
      item.classList.add("toast-leaving");
      setTimeout(() => item.remove(), 180);
    };
    item.querySelector(".toast-close")?.addEventListener("click", remove);
    stack.appendChild(item);
    while (stack.children.length > 4) stack.firstElementChild?.remove();
    setTimeout(remove, isErr ? 5200 : 3400);
    return;
  }
  const el = $("#toast");
  if (!el) return;
  el.textContent = msg;
  el.style.borderColor = isErr ? "#f43f5e" : "#38bdf8";
  el.classList.remove("hidden");
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => el.classList.add("hidden"), 3500);
}

function _isTrackedJobRequest(url, opts) {
  const m = String(opts?.method || "GET").toUpperCase();
  if (m !== "POST") return false;
  const u = String(url || "");
  return TRACKED_JOB_POST_PREFIXES.some((p) => u.startsWith(p));
}

async function pollActiveJobsNow({ forceSlots = false } = {}) {
  if (window.AlfredAuth && !window.AlfredAuth.isAuthenticated()) return;
  if (jobsPollInFlight) return;
  jobsPollInFlight = true;
  try {
    const onAdminJobs = activeTab === "system" && activeSubtabs.system === "jobs";
    const qs = `?recent_limit=${onAdminJobs ? 40 : 20}${forceSlots ? "&force_slots=1" : ""}`;
    const res = await fetch(`/api/jobs/active${qs}`, { headers: { Accept: "application/json" } });
    if (res.status === 401) {
      window.AlfredAuth?.handleUnauthorized?.();
      return;
    }
    if (!res.ok) return;
    const aj = await res.json();
    window.AlfredExt?.renderJobsTray?.(aj);
    if (onAdminJobs) window.AlfredWorkspace?.renderAdminJobsDashboard?.(aj);
    syncJobsFastPolling(Number(aj?.count || 0));
  } catch {
  } finally {
    jobsPollInFlight = false;
  }
}

function syncJobsFastPolling(activeCount) {
  const modalOpen = !!$("#jobs-tray")?.open;
  const onAdminJobs = activeTab === "system" && activeSubtabs.system === "jobs" && !window.AlfredWorkspace?.isAdminJobsPaused?.();
  if (activeCount > 0 || modalOpen || onAdminJobs) {
    if (!jobsFastPollTimer) {
      jobsFastPollTimer = setInterval(() => {
        if (!document.hidden && !jobsPollInFlight && (!window.AlfredAuth || window.AlfredAuth.isAuthenticated())) {
          pollActiveJobsNow();
        }
      }, 3000);
    }
  } else if (jobsFastPollTimer) {
    clearInterval(jobsFastPollTimer);
    jobsFastPollTimer = null;
  }
}

function boostJobsPolling() {
  setTimeout(() => pollActiveJobsNow(), 150);
  syncJobsFastPolling(1);
}

const _inFlightGetRequests = new Map();
const _apiGetCache = new Map(); // url -> { ts, data }
const _API_GET_TTL_MS = 12000;
const _API_NO_CACHE_PREFIXES = [
  "/api/auth/",
  "/api/jobs/",
  "/api/header-status",
  "/api/dreaming/status",
  "/api/bridges/backfill/status",
  "/api/sentiment/backfill/status",
  "/api/docker/logs",
  "/api/audio/stt/refine/",
];

function _canCacheGet(url) {
  const u = String(url || "");
  return !_API_NO_CACHE_PREFIXES.some((p) => u.startsWith(p));
}

window.AlfredInvalidateApiCache = function invalidateApiCache(prefix = "") {
  if (!prefix) {
    _apiGetCache.clear();
    return;
  }
  for (const k of Array.from(_apiGetCache.keys())) {
    if (k.startsWith(prefix)) _apiGetCache.delete(k);
  }
};

function _debounce(fn, delayMs = 180) {
  let timer = null;
  return (...args) => {
    if (timer) clearTimeout(timer);
    timer = setTimeout(() => {
      timer = null;
      fn(...args);
    }, delayMs);
  };
}

async function apiJson(url, opts = {}) {
  const method = String(opts.method || "GET").toUpperCase();
  if (method !== "GET") {
    _apiGetCache.clear();
  }
  const canCache = method === "GET" && !opts.signal && !opts.noCache && !opts.noDedup && _canCacheGet(url);
  if (canCache) {
    const hit = _apiGetCache.get(url);
    if (hit && (Date.now() - hit.ts) < _API_GET_TTL_MS) {
      return hit.data;
    }
  }
  const canDedup = method === "GET" && !opts.signal && !opts.noDedup;
  if (canDedup && _inFlightGetRequests.has(url)) {
    return _inFlightGetRequests.get(url);
  }
  const isTracked = _isTrackedJobRequest(url, opts);
  if (isTracked) boostJobsPolling();
  const reqPromise = (async () => {
    try {
      const res = await fetch(url, {
        headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
        ...opts,
      });
      const data = await res.json().catch(() => ({}));
      if (res.status === 401 && data && data.auth_required) {
        window.AlfredAuth?.handleUnauthorized?.();
        throw new Error(data.error || "Wymagane logowanie PIN");
      }
      if (!res.ok) {
        throw new Error(data.error || `HTTP ${res.status}`);
      }
      if (canCache) {
        _apiGetCache.set(url, { ts: Date.now(), data });
        if (_apiGetCache.size > 60) {
          const oldest = _apiGetCache.keys().next().value;
          if (oldest) _apiGetCache.delete(oldest);
        }
      }
      return data;
    } finally {
      if (canDedup) _inFlightGetRequests.delete(url);
      if (isTracked) setTimeout(() => pollActiveJobsNow(), 180);
    }
  })();
  if (canDedup) _inFlightGetRequests.set(url, reqPromise);
  return reqPromise;
}

// ---------------------------------------------------------------------------
// Navigation & Header Links
// ---------------------------------------------------------------------------

function initHeaderLinks() {
  const host = window.location.hostname || "172.23.0.7";
  $("#link-bocian").href = `https://${host}:8443`;
  $("#link-gemma").href = `https://${host}:8445`;
  $("#link-qwen").href = `https://${host}:8447`;
}

function _syncUrlHash(tab, sub = null, { push = false } = {}) {
  const targetHash = sub ? `#${tab}/${sub}` : `#${tab}`;
  if (window.location.hash !== targetHash) {
    if (push) history.pushState({ tab, sub }, "", targetHash);
    else history.replaceState({ tab, sub }, "", targetHash);
  }
  _renderTopbarBreadcrumb(tab, sub);
}

function _renderTopbarBreadcrumb(tab, sub = null) {
  const el = $("#topbar-breadcrumb");
  if (!el) return;
  if (!tab || tab === "home") {
    el.classList.add("hidden");
    el.innerHTML = "";
    return;
  }
  const navBtn = document.querySelector(`.nav-btn[data-tab="${CSS.escape(tab)}"] .nav-lbl`);
  const secLabel = navBtn ? navBtn.textContent.trim() : tab;
  const subBtn = sub ? document.querySelector(`[data-subtab-group="${CSS.escape(tab)}"] .subtab-btn[data-subtab="${CSS.escape(sub)}"]`) : null;
  const subLabel = subBtn ? subBtn.textContent.trim() : "";
  el.classList.remove("hidden");
  el.innerHTML = `<button type="button" class="bc-link" data-bc-nav="home">Pulpit</button><span class="bc-sep">›</span><button type="button" class="bc-link" data-bc-nav="${esc(tab)}">${esc(secLabel)}</button>${subLabel ? `<span class="bc-sep">›</span><span class="bc-cur">${esc(subLabel)}</span>` : ""}`;
}

function _closeMobileSidebar() {
  const shell = $(".app-shell");
  if (shell) shell.classList.remove("mobile-sidebar-open");
  $("#mobile-sidebar-backdrop")?.classList.add("hidden");
  document.body.classList.remove("mobile-drawer-open");
}

function _openMobileSidebar() {
  const shell = $(".app-shell");
  if (shell) shell.classList.add("mobile-sidebar-open");
  $("#mobile-sidebar-backdrop")?.classList.remove("hidden");
  document.body.classList.add("mobile-drawer-open");
}

function _syncMobileBottomNav(tab) {
  $$("#mobile-bottom-nav .mbn-btn[data-mbn-tab]").forEach((b) => {
    b.classList.toggle("active", b.dataset.mbnTab === tab);
  });
}

function initSidebarTreeNav() {
  const nav = $(".sidebar .nav");
  if (!nav || nav.dataset.treeInitialized === "1") return;
  nav.dataset.treeInitialized = "1";

  Object.keys(SECTION_SUBTABS).forEach((tab) => {
    const parentBtn = nav.querySelector(`.nav-btn[data-tab="${tab}"]`);
    const bar = $(`[data-subtab-group="${tab}"]`);
    if (!parentBtn || !bar) return;
    const subBtns = Array.from(bar.querySelectorAll(".subtab-btn[data-subtab]"));
    if (!subBtns.length) return;

    // Wrap parent button inside a collapsible tree node
    const node = document.createElement("div");
    node.className = "nav-tree-node";
    node.dataset.treeTab = tab;

    const head = document.createElement("div");
    head.className = "nav-tree-head";

    const toggle = document.createElement("button");
    toggle.type = "button";
    toggle.className = "nav-tree-toggle";
    toggle.setAttribute("aria-expanded", "false");
    toggle.setAttribute("aria-label", "Rozwiń lub zwiń podsekcje");
    toggle.title = "Rozwiń / zwiń gałąź menu";
    toggle.textContent = "▸";

    const kids = document.createElement("div");
    kids.className = "nav-tree-children";

    subBtns.forEach((sb) => {
      const sub = sb.dataset.subtab;
      const leaf = document.createElement("button");
      leaf.type = "button";
      leaf.className = "nav-tree-leaf" + (sb.classList.contains("subtab-danger") ? " nav-tree-leaf-danger" : "");
      leaf.dataset.navTab = tab;
      leaf.dataset.navSub = sub;
      leaf.textContent = sb.textContent.trim();
      leaf.addEventListener("click", () => {
        if (activeTab === tab) {
          switchSectionSubtab(tab, sub, { syncHash: true, loadData: true });
          _closeMobileSidebar();
        } else {
          switchTab(tab, sub);
        }
      });
      kids.appendChild(leaf);
    });

    parentBtn.parentNode.insertBefore(node, parentBtn);
    head.appendChild(parentBtn);
    head.appendChild(toggle);
    node.appendChild(head);
    node.appendChild(kids);

    toggle.addEventListener("click", (e) => {
      e.stopPropagation();
      const willOpen = !node.classList.contains("is-open");
      node.classList.toggle("is-open", willOpen);
      node.dataset.userToggled = willOpen ? "open" : "closed";
      toggle.setAttribute("aria-expanded", String(willOpen));
      toggle.textContent = willOpen ? "▾" : "▸";
    });

    // On mobile: for large sections (> 5 leaves, like System), replace bloated horizontal tab strip
    // with a compact native mobile subview selector while keeping <= 5 sections as crisp mobile tabs.
    if (subBtns.length > 5 && !bar.parentNode.querySelector(`.mobile-subtab-select-wrap[data-mobile-sub-for="${tab}"]`)) {
      bar.classList.add("subtab-bar-mobile-select-mode");
      const wrap = document.createElement("div");
      wrap.className = "mobile-subtab-select-wrap";
      wrap.dataset.mobileSubFor = tab;
      const lbl = document.createElement("span");
      lbl.className = "muted-note";
      lbl.textContent = "Widok:";
      const sel = document.createElement("select");
      sel.className = "select-sm mobile-subtab-select";
      sel.dataset.mobileSubSelect = tab;
      sel.setAttribute("aria-label", `Wybierz podsekcję (${tab})`);
      subBtns.forEach((sb) => {
        const opt = document.createElement("option");
        opt.value = sb.dataset.subtab;
        opt.textContent = sb.textContent.trim();
        sel.appendChild(opt);
      });
      sel.addEventListener("change", () => {
        if (sel.value) switchSectionSubtab(tab, sel.value, { syncHash: true, loadData: true });
      });
      wrap.appendChild(lbl);
      wrap.appendChild(sel);
      bar.parentNode.insertBefore(wrap, bar);
    }
  });
}

function syncSidebarTreeState(tab, sub) {
  $$(".nav-tree-node").forEach((node) => {
    const t = node.dataset.treeTab;
    const isCurrent = t === tab;
    node.classList.toggle("is-active-branch", isCurrent);
    if (isCurrent) {
      node.classList.add("is-open");
      const tog = node.querySelector(".nav-tree-toggle");
      if (tog) {
        tog.setAttribute("aria-expanded", "true");
        tog.textContent = "▾";
      }
    } else if (node.dataset.userToggled !== "open") {
      node.classList.remove("is-open");
      const tog = node.querySelector(".nav-tree-toggle");
      if (tog) {
        tog.setAttribute("aria-expanded", "false");
        tog.textContent = "▸";
      }
    }
  });
  $$(".nav-tree-leaf").forEach((leaf) => {
    leaf.classList.toggle("active", leaf.dataset.navTab === tab && leaf.dataset.navSub === sub);
  });
  const mSel = $(`.mobile-subtab-select[data-mobile-sub-select="${tab}"]`);
  if (mSel && sub) mSel.value = sub;

  // Update breadcrumb + crisp title showing active leaf
  const bc = $("#topbar-breadcrumb");
  const parentLbl = $(`.nav-btn[data-tab="${tab}"] .nav-lbl`)?.textContent?.trim() || tab;
  const leafLbl = sub ? $(`[data-subtab-group="${tab}"] .subtab-btn[data-subtab="${sub}"]`)?.textContent?.trim() : "";
  if (bc) {
    if (leafLbl) {
      bc.innerHTML = `<span>${esc(parentLbl)}</span> <span class="bc-sep">›</span> <strong>${esc(leafLbl)}</strong>`;
      bc.classList.remove("hidden");
    } else {
      bc.classList.add("hidden");
    }
  }
  if ($("#page-title") && leafLbl) {
    $("#page-title").textContent = leafLbl;
  }
}

function _resolveDefaultSubtab(tab) {
  const list = SECTION_SUBTABS[tab];
  if (!list || !list.length) return null;
  try {
    const saved = sessionStorage.getItem(`alfred_subtab_${tab}`);
    if (saved && list.includes(saved)) return saved;
  } catch {}
  return list[0];
}

function switchSectionSubtab(tab, sub, { syncHash = true, loadData = true } = {}) {
  const list = SECTION_SUBTABS[tab];
  if (!list || !list.length) return null;
  const resolved = list.includes(sub) ? sub : _resolveDefaultSubtab(tab);
  activeSubtabs[tab] = resolved;
  try { sessionStorage.setItem(`alfred_subtab_${tab}`, resolved); } catch {}
  $$(`[data-subtab-group="${tab}"] .subtab-btn`).forEach((b) =>
    b.classList.toggle("active", b.dataset.subtab === resolved)
  );
  $$(`#tab-${tab} > .subpanel`).forEach((p) =>
    p.classList.toggle("active", p.id === `subpanel-${tab}-${resolved}`)
  );
  if (tab === "sentiment") {
    $("#sentiment-filters-wrap")?.classList.toggle("hidden", resolved === "settings");
  }
  if (activeTab === tab) syncSidebarTreeState(tab, resolved);
  if (syncHash && activeTab === tab) _syncUrlHash(tab, resolved, { push: true });
  if (!loadData) return resolved;

  // Lazy loaders per unified subtab (only run on direct subtab clicks; switchTab delegates initial load to refreshActiveTab)
  if (tab === "proactive") {
    if (resolved === "today") window.AlfredExt?.loadPresenceStatus?.();
    else if (resolved === "zones") window.AlfredExt?.loadAudioZones?.();
    else if (resolved === "places") window.AlfredExt?.loadPlacesAndCalendars?.();
  } else if (tab === "shopping") {
    window.AlfredLedger?.loadShoppingTab?.(resolved);
  } else if (tab === "expenses") {
    window.AlfredLedger?.loadExpensesTab?.(resolved);
  } else if (tab === "memory") {
    if (resolved === "kg") {
      loadKG().catch(() => {});
      setTimeout(() => kgExplorer?.wake?.(), 80);
    } else if (resolved === "inbox") {
      window.AlfredExt?.loadKnowledgeInbox?.();
      window.AlfredWorkspace?.loadHygieneRules?.();
    } else if (resolved === "dreaming") {
      loadDreamingStatus().catch(() => {});
    } else if (resolved === "browser") {
      loadMemoryBrowse().catch(() => {});
    }
  } else if (tab === "persons") {
    if (resolved === "discovery") {
      loadBridgeContactsDiscovery().catch(() => {});
      window.AlfredExt?.loadPersonMatchSuggestions?.();
    } else if (resolved === "voiceprints") {
      loadBiometricsTab({ skipPersons: personsCache.length > 0 }).catch(() => {});
    } else if (resolved === "clusters") {
      loadBiometricsTab({ skipPersons: personsCache.length > 0 })
        .then(() => loadBiometricsL1Attribution().catch(() => {}))
        .catch(() => {});
    } else if (resolved === "quality") {
      loadBiometricsTab({ skipPersons: personsCache.length > 0 })
        .then(() => window.AlfredExt?.loadBiometricsMatrix?.())
        .catch(() => {});
    }
  } else if (tab === "sentiment" && resolved === "settings") {
    loadSentimentModelConfig().catch(() => {});
    window.AlfredWorkspace?.loadSentimentLearning?.();
  } else if (tab === "bridges") {
    if (resolved === "backfill" && !backfillCatalogAll.length) {
      loadBackfillChatsCatalog(false).catch(() => {});
    } else if (resolved === "signal" && !signalChatOverviewCache) {
      apiJson("/api/bridges/signal/chat-config").then(renderSignalChatPanel).catch(() => {});
    } else if (resolved === "scopes") {
      renderBridgeChatScopesTable();
    }
  } else if (tab === "calendars") {
    window.AlfredWorkspace?.loadCalendarsTab?.(resolved);
  } else if (tab === "accounts") {
    window.AlfredLedger?.loadEReceiptsPanel?.();
  } else if (tab === "system") {
    if (resolved === "telemetry") {
      loadOverview().catch(() => {});
      window.AlfredExt?.loadSystemTelemetry?.();
    } else if (resolved === "models") {
      loadGlobalTtsConfig().catch(() => {});
      window.AlfredWorkspace?.loadSttConfig?.();
      window.AlfredWorkspace?.onTabLoad?.("system", "models");
    } else if (resolved === "mcp_router") {
      loadOverview().catch(() => {});
      window.AlfredWorkspace?.loadMcpPanel?.();
      window.AlfredWorkspace?.loadRouterExamples?.();
    } else if (resolved === "jobs") {
      window.AlfredWorkspace?.loadSchedulePanel?.();
    } else if (resolved === "agents") {
      window.AlfredWorkspace?.loadDomainAgentsPanel?.();
    } else if (resolved === "config") {
      loadConfig().catch(() => {});
    } else if (resolved === "backup") {
      window.AlfredExt?.loadBackupStatus?.();
      window.AlfredWorkspace?.loadSafetySnapshots?.();
    } else if (resolved === "logs") {
      loadDockerLogs().catch(() => {});
    } else if (resolved === "audit") {
      loadAudit().catch(() => {});
      window.AlfredExt?.loadAuditSummary?.();
    } else if (resolved === "cleanup") {
      loadCleanupTab().catch(() => {});
    }
    window.AlfredWorkspace?.syncScheduleLivePolling?.(tab, resolved);
  }
  return resolved;
}

function switchTab(tabSpec, explicitSub = null, { pushHistory = true } = {}) {
  const raw = String(tabSpec || "home").replace(/^#/, "").trim();
  const [rawTab, hashSub] = raw.split("/");
  const [tab, reqSub] = resolveTabAlias(rawTab, explicitSub || hashSub || null);
  const changed = tab !== activeTab;
  activeTab = tab;
  $$(".nav-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  $$(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tab}`));
  $("#page-title").textContent = TAB_TITLES[tab] || tab;
  _syncMobileBottomNav(tab);
  _closeMobileSidebar();
  stopBridgePolling();
  window.AlfredWorkspace?.syncScheduleLivePolling?.(tab, activeSubtabs.system);
  const chosenSub = SECTION_SUBTABS[tab]
    ? switchSectionSubtab(tab, reqSub, { syncHash: false, loadData: false })
    : null;
  syncSidebarTreeState(tab, chosenSub);
  _syncUrlHash(tab, chosenSub, { push: pushHistory && changed });
  syncJobsFastPolling(Number(window.AlfredExt?._lastActiveJobs?.count || 0));
  refreshActiveTab();
}

function scopePillHtml(scope, flags = []) {
  const sc = String(scope || "HOUSEHOLD");
  const fl = Array.isArray(flags) ? flags.map((x) => String(x).toUpperCase()) : [];
  if (sc.startsWith("PRIVATE:") || fl.includes("SECRET")) {
    const icon = fl.includes("SECRET") ? "🗝️" : "🔐";
    const lbl = fl.includes("SECRET") && !sc.startsWith("PRIVATE:") ? `${sc} • SECRET` : (fl.includes("SECRET") ? `${sc} • SECRET` : sc);
    return `<span class="pill pill-vault">${icon} ${esc(lbl)}</span>`;
  }
  if (fl.includes("PUBLIC")) return `<span class="pill pill-blue">🌍 Publiczny (GUESTS+)</span>`;
  if (fl.includes("RELATIVES")) return `<span class="pill pill-purple">👴 Bliscy (RELATIVES)</span>`;
  if (fl.includes("CARETAKER")) return `<span class="pill pill-blue">🧸 Opiekunka</span>`;
  if (fl.includes("HIDE_FROM_CHILDREN")) return `<span class="pill pill-warn">🔞 Tylko dorośli</span>`;
  return `<span class="pill pill-ok">🏠 ${esc(sc)}</span>`;
}

function setDebugModeUI(enabled) {
  debugModeEnabled = !!enabled;
  const hh = window.AlfredHousehold;
  const vaultsShort = hh ? hh.vaultsShortSummary() : "PRIVATE:*";
  const vaultsCode = hh ? hh.vaultsCodeHtml() : "<code>PRIVATE:*</code>";
  const badge = $("#debug-badge");
  if (badge) badge.classList.toggle("hidden", !debugModeEnabled);
  const shield = $("#vault-shield");
  if (shield) {
    shield.classList.toggle("vault-unlocked", debugModeEnabled);
    shield.innerHTML = debugModeEnabled
      ? `🔓 Sejfy: <strong>WIDOCZNE (DEBUG)</strong>
         <div class="vault-shield-sub">HOUSEHOLD + ${esc(vaultsShort)}</div>`
      : `🔒 Sejfy: <strong>ZABLOKOWANE</strong>
         <div class="vault-shield-sub">Tylko HOUSEHOLD • Czat: SOLO / 1:1</div>`;
  }
  const memAlert = $("#memory-vault-alert");
  if (memAlert) {
    memAlert.className = debugModeEnabled ? "alert alert-warn" : "alert alert-info";
    memAlert.innerHTML = debugModeEnabled
      ? `🔓 <strong>TRYB DEBUG AKTYWNY:</strong> Masz pełny podgląd zarówno <strong>wspólnej pamięci domowej (<code>HOUSEHOLD</code>)</strong>, jak i <strong>sejfów osobistych (${vaultsCode}, <code>SECRET</code>)</strong>. Użyj filtra zakresu w przeglądarce poniżej. Wyłącz tryb debug (<code>admin_debug.sh off</code>), aby ponownie zablokować sejfy.`
      : `🔒 <strong>Izolacja sejfów aktywna (Tryb normalny):</strong> Panel pokazuje wyłącznie <strong>wspólną pamięć domową (<code>HOUSEHOLD</code>)</strong> — nadal w 100% lokalną i prywatną dla domowników. Osobiste sejfy ${vaultsCode} oraz flaga <code>SECRET</code> są ukryte i chronione przed kasowaniem.`;
  }
  const locked = $("#memory-debug-locked");
  const browser = $("#memory-debug-browser");
  if (locked) locked.classList.toggle("hidden", debugModeEnabled);
  if (browser) browser.classList.toggle("hidden", !debugModeEnabled);
  const kgVaultWrap = $("#kg-debug-vaults-wrap");
  if (kgVaultWrap) kgVaultWrap.classList.toggle("hidden", !debugModeEnabled);
  const auditVaultCard = $("#audit-vault-card");
  if (auditVaultCard) auditVaultCard.classList.toggle("hidden", !debugModeEnabled);
  const delChatVaultsWrap = $("#del-chat-vaults-wrap");
  if (delChatVaultsWrap) delChatVaultsWrap.classList.toggle("hidden", !debugModeEnabled);
  const sentOtherDmBtn = $("#sent-cat-other-dm");
  if (sentOtherDmBtn) sentOtherDmBtn.classList.toggle("hidden", !debugModeEnabled);
  const sentBfOtherDmOpt = $("#sent-bf-cat-other-dm");
  if (sentBfOtherDmOpt) sentBfOtherDmOpt.classList.toggle("hidden", !debugModeEnabled);
}

function updateChatContextSummary() {
  const el = $("#chat-ctx-summary");
  if (!el) return;
  const hh = window.AlfredHousehold;
  const defaultUid = window.AlfredAuth?.getCurrentUserId?.() || hh?.primaryAdultId?.() || "przemek";
  const speaker = $("#chat-speaker")?.value || defaultUid;
  const hm = $("#chat-house-mode")?.value || (hh ? hh.soloModeFor(defaultUid) : "SOLO_PRZEMEK");
  const soloOwner = hh ? hh.parseSoloModeOwner(hm) : (hm.startsWith("SOLO_") ? hm.slice(5).toLowerCase() : "");
  const isAdultSp = hh ? hh.isAdult(speaker) : ["przemek", "marta"].includes(speaker);
  const zone = $("#chat-zone")?.value || "biuro";
  const chVal = $("#chat-channel")?.value || "public";
  const ch = chVal === "private" ? "🔒 1:1" : "🔊 głos";
  const mode = $("#chat-mode")?.value || "auto";
  const remote = !!$("#chat-remote")?.checked;
  const flags = [];
  if ($("#chat-children")?.checked) flags.push("👶");
  if (remote) flags.push("📞");
  if ($("#chat-private")?.checked) flags.push("🔕 PRIV");
  el.textContent = `${zone} • ${ch} • ${mode}${flags.length ? " • " + flags.join(" ") : ""}`;
  el.className = "pill " + ($("#chat-private")?.checked ? "pill-warn" : "pill-muted");

  // Live vault-access / speaker indicator so user immediately sees whether personal vault unlocks in current simulation settings
  const vPill = $("#chat-vault-live-pill");
  if (vPill) {
    vPill.style.cursor = "";
    if (speaker === "auto") {
      const cnt = biometricsCache ? Number(biometricsCache.enrolled_count || 0) : null;
      const thPct = biometricsCache ? Math.round(Number(biometricsCache.threshold || 0.58) * 100) : 58;
      vPill.style.cursor = "pointer";
      if (cnt === 0) {
        vPill.textContent = "⚠️ Auto: brak wzorców głosu (nagraj w 🧬 Biometria)";
        vPill.className = "pill pill-warn";
        vPill.title = "Kliknij, aby pobrać / nagrać próbki głosu domowników w zakładce 🧬 Biometria głosu";
      } else {
        const lastInfo = lastBiometricSpeaker ? ` • ost.: ${lastBiometricSpeaker}` : "";
        const cntLabel = cnt !== null ? `${cnt} wzorc.` : "ładowanie…";
        vPill.textContent = `🧬 Auto: biometria (${cntLabel}, próg ${thPct}%${lastInfo})`;
        vPill.className = "pill pill-blue";
        vPill.title = "Kliknij, aby zarządzać, nagrywać lub pobierać próbki głosu w zakładce 👥 Osoby";
      }
    } else if (!isAdultSp) {
      vPill.textContent = "🚫 Blokada wake (nie-domownik)";
      vPill.className = "pill pill-err";
    } else if (remote && chVal !== "private") {
      vPill.textContent = "📞 REMOTE_AUDIENCE (0 pamięci głośno)";
      vPill.className = "pill pill-warn";
    } else if (chVal === "private" || (soloOwner && soloOwner === speaker)) {
      const who = hh ? hh.vaultLabel(speaker) : `Sejf: ${speaker}`;
      vPill.textContent = `🔐 ${who}: AKTYWNY (lokalnie)`;
      vPill.className = "pill pill-vault";
    } else if (hm === "FAMILY") {
      vPill.textContent = "🏠 Tylko HOUSEHOLD (sejfy wstrzymane)";
      vPill.className = "pill pill-ok";
    } else {
      vPill.textContent = `🛡️ Tryb ${hm} (sejfy zablokowane)`;
      vPill.className = "pill pill-warn";
    }
  }
}

function buildChatExportObject() {
  const entries = loadChatHistory();
  const messages = entries.map((e, idx) => {
    const tsIso = e.ts ? new Date(e.ts).toISOString() : null;
    if (e.role === "user") {
      return {
        index: idx + 1,
        role: "user",
        ts: e.ts || null,
        ts_iso: tsIso,
        text: e.text || "",
        ctx_label: e.ctxLabel || "",
        request: e.request || null,
      };
    }
    if (e.role === "alfred") {
      const r = e.res || {};
      return {
        index: idx + 1,
        role: "alfred",
        ts: e.ts || null,
        ts_iso: tsIso,
        text: r.text ?? e.text ?? "",
        denied: !!r.denied,
        deny_reason: r.deny_reason || null,
        route: r.route || null,
        backend: r.backend || null,
        model_used: r.model_used || null,
        ttft_ms: r.ttft_ms ?? null,
        total_ms: r.total_ms ?? null,
        channel: r.channel || null,
        vault_used: !!r.vault_used,
        vault_withheld: !!r.vault_withheld,
        sensitive_context_downgrade: !!r.sensitive_context_downgrade,
        pii_masked: r.pii_masked || [],
        l3_used: r.l3_used ?? 0,
        historical_l2_used: r.historical_l2_used ?? 0,
        messages_used: r.messages_used ?? 0,
        digests_used: r.digests_used ?? 0,
        saved_to_memory: !!r.saved_to_memory,
        memory_save: r.memory_save || null,
        tool_results: r.tool_results || [],
        blocked_tools: r.blocked_tools || [],
        signal_details: r.signal_details || null,
        private_channel_note: r.private_channel_note || null,
        chime_confirm: !!r.chime_confirm,
        has_more: !!r.has_more,
        speaker: r.speaker || null,
        speaker_name: r.speaker_name || null,
        biometrics: r.biometrics || null,
        filler_played: !!r.filler_played,
        filler_text: r.filler_text || null,
        filler_delay_ms: r.filler_delay_ms ?? null,
        debug_context: r.debug_context || null,
        raw_response: r,
      };
    }
    if (e.role === "transcript") {
      return {
        index: idx + 1,
        role: "transcript",
        ts: e.ts || null,
        ts_iso: tsIso,
        time: e.time || "",
        speaker: e.speaker || "unknown",
        speaker_name: e.speaker_name || e.speaker || "Nieznany głos",
        speaker_mode: e.speaker_mode || "auto",
        bio_score: e.bio_score ?? null,
        bio_confident: !!e.bio_confident,
        text: e.text || "",
        text_fast: e.text_fast || null,
        refined: !!e.refined,
        refine_model: e.refine_model || null,
        refine_latency_ms: e.refine_latency_ms ?? null,
        action: e.action || "ambient_ignored",
        badge: e.badge || "👂 Tło",
        zone: e.zone || "",
        stt_ms: e.stt_ms ?? null,
        inbox_clip_id: e.inbox_clip_id || null,
        l1_utterance_id: e.l1_utterance_id ?? null,
      };
    }
    return {
      index: idx + 1,
      role: e.role || "error",
      ts: e.ts || null,
      ts_iso: tsIso,
      text: e.text || "",
    };
  });
  return {
    schema: "alfred-admin-chat-export-v2",
    exported_at: new Date().toISOString(),
    debug_mode: !!debugModeEnabled,
    entries_count: messages.length,
    current_ui_prefs: {
      speaker: $("#chat-speaker")?.value || null,
      zone: $("#chat-zone")?.value || null,
      house_mode: $("#chat-house-mode")?.value || null,
      channel: $("#chat-channel")?.value || null,
      chat_mode: $("#chat-mode")?.value || null,
      children_present: !!$("#chat-children")?.checked,
      remote_audience: !!$("#chat-remote")?.checked,
      private_mode: !!$("#chat-private")?.checked,
      save_to_memory: !!$("#chat-save-memory")?.checked,
      voice_reply: !!$("#chat-voice-reply")?.checked,
      enable_fillers: $("#chat-voice-fillers") ? !!$("#chat-voice-fillers").checked : true,
    },
    messages,
  };
}

function _chatExportStamp() {
  const d = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}_${pad(d.getHours())}-${pad(d.getMinutes())}`;
}

function exportChatHistoryJson() {
  const payload = buildChatExportObject();
  if (!payload.messages.length) {
    showToast("Historia czatu jest pusta", true);
    return;
  }
  const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json;charset=utf-8" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `alfred-chat-debug-${_chatExportStamp()}.json`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1500);
  showToast(`Pobrano pełną historię czatu z debugiem (.json, ${payload.messages.length} wpisów)`);
}

async function copyChatHistoryJson() {
  const payload = buildChatExportObject();
  if (!payload.messages.length) {
    showToast("Historia czatu jest pusta", true);
    return;
  }
  try {
    await navigator.clipboard.writeText(JSON.stringify(payload, null, 2));
    showToast(`Skopiowano pełny JSON historii czatu (${payload.messages.length} wpisów)`);
  } catch {
    showToast("Nie udało się skopiować do schowka", true);
  }
}

function exportChatHistoryMarkdown() {
  const payload = buildChatExportObject();
  if (!payload.messages.length) {
    showToast("Historia czatu jest pusta", true);
    return;
  }
  const lines = [
    `# Historia czatu Alfreda (${new Date().toLocaleString("pl-PL")})`,
    `- Tryb Debug: \`${payload.debug_mode ? "ON" : "OFF"}\` • Wpisów: **${payload.messages.length}**`,
    "",
  ];
  for (const m of payload.messages) {
    const timeStr = m.ts_iso ? fmtTime(m.ts_iso) : "—";
    if (m.role === "user") {
      lines.push(`### 👤 Użytkownik (${m.ctx_label || "—"}) • ${timeStr}`);
      lines.push(m.text);
      if (m.request) {
        lines.push("", "```json", JSON.stringify({ request: m.request }, null, 2), "```");
      }
    } else if (m.role === "alfred") {
      const modelTag = m.model_used && m.model_used !== m.backend ? ` (${m.model_used})` : "";
      lines.push(`### 🤖 Alfred — \`${m.route || "?"}\` • \`${(m.backend || "?") + modelTag}\` • TTFT ${m.ttft_ms ?? "?"} ms / Razem ${m.total_ms ?? "?"} ms • ${timeStr}`);
      lines.push(m.denied ? `🚫 ${m.deny_reason}` : m.text);
      if (m.signal_details) lines.push("", `> 📱 Signal: ${m.signal_details}`);
      if (m.private_channel_note) lines.push("", `> 🛡️ Prywatność: ${m.private_channel_note}`);
      if (m.tool_results && m.tool_results.length) {
        lines.push("", "**HA tool_calls:**", "```json", JSON.stringify(m.tool_results, null, 2), "```");
      }
      if (m.debug_context) {
        lines.push("", "**Debug Context (pełny JSON):**", "```json", JSON.stringify(m.debug_context, null, 2), "```");
      } else {
        lines.push("", "**Metadane odpowiedzi (JSON):**", "```json", JSON.stringify(m.raw_response, null, 2), "```");
      }
    } else if (m.role === "transcript") {
      const bioStr = m.bio_score != null ? ` (🧬 ${Math.round(Number(m.bio_score) * 100)}%)` : "";
      lines.push(`- \`${m.time || timeStr}\` **${m.speaker_name || m.speaker}**${bioStr} _[${m.badge || m.action}]_: ${m.text}`);
    } else {
      lines.push(`### ⚠️ Błąd • ${timeStr}`, m.text);
    }
    lines.push("");
  }
  const blob = new Blob([lines.join("\n")], { type: "text/markdown;charset=utf-8" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `alfred-chat-debug-${_chatExportStamp()}.md`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1500);
  showToast(`Pobrano historię czatu z blokami debug JSON (.md, ${payload.messages.length} wpisów)`);
}

function stopBridgePolling() {
  if (waPollTimer) { clearInterval(waPollTimer); waPollTimer = null; }
  if (fbPollTimer) { clearInterval(fbPollTimer); fbPollTimer = null; }
  if (sigPollTimer) { clearInterval(sigPollTimer); sigPollTimer = null; }
  if (dreamingPollTimer) { clearInterval(dreamingPollTimer); dreamingPollTimer = null; }
  if (backfillPollTimer) { clearInterval(backfillPollTimer); backfillPollTimer = null; }
  if (sentimentPollTimer) { clearInterval(sentimentPollTimer); sentimentPollTimer = null; }
  if (logAutoTailTimer) {
    clearInterval(logAutoTailTimer);
    logAutoTailTimer = null;
    const at = $("#log-autotail");
    if (at) at.checked = false;
  }
}

async function refreshActiveTab() {
  const refBtn = $("#btn-refresh");
  if (refBtn) refBtn.classList.add("is-busy");
  try {
    if (activeTab !== "system" && activeTab !== "chat" && activeTab !== "home") {
      pingHeaderStatus({ silent: true });
    }
    if (activeTab === "home") {
      if (window.AlfredExt?.loadHomeTab) {
        await window.AlfredExt.loadHomeTab();
      } else {
        const kpiWrap = $("#home-kpi-cards");
        if (kpiWrap) {
          kpiWrap.innerHTML = `<div class="alert alert-err" style="grid-column:1 / -1">Nie udało się zainicjować modułu Pulpitu (<code>extensions.js</code>). Odśwież stronę (<code>Ctrl+Shift+R</code>) lub sprawdź konsolę przeglądarki.</div>`;
        }
      }
    } else if (activeTab === "proactive") {
      await loadProactiveTab(false);
    } else if (activeTab === "shopping") {
      await window.AlfredLedger?.loadShoppingTab?.(activeSubtabs.shopping || "list");
    } else if (activeTab === "expenses") {
      await window.AlfredLedger?.loadExpensesTab?.(activeSubtabs.expenses || "overview");
    } else if (activeTab === "memory") {
      const mSub = activeSubtabs.memory || "inbox";
      const tasks = [loadMemory({ subtab: mSub })];
      if (mSub === "kg") {
        tasks.push(loadKG().then(() => kgExplorer?.wake?.()));
      } else if (mSub === "inbox") {
        window.AlfredWorkspace?.loadHygieneRules?.();
      }
      await Promise.all(tasks);
    } else if (activeTab === "persons") {
      const pSub = activeSubtabs.persons || "directory";
      const needsBio = pSub === "voiceprints" || pSub === "clusters" || pSub === "quality";
      await loadPersonsTab({ loadDiscovery: pSub === "discovery", skipBiometrics: needsBio });
      if (needsBio) {
        await loadBiometricsTab({ skipPersons: true });
        if (pSub === "clusters") {
          await loadBiometricsL1Attribution().catch(() => {});
        } else if (pSub === "quality") {
          window.AlfredExt?.loadBiometricsMatrix?.();
        }
      }
    } else if (activeTab === "sentiment") {
      await loadSentimentTab();
      if ((activeSubtabs.sentiment || "dashboard") === "settings") {
        window.AlfredWorkspace?.loadSentimentLearning?.();
      }
    } else if (activeTab === "bridges") {
      await loadBridgesTab();
      const bSub = activeSubtabs.bridges || "accounts";
      if (bSub === "backfill" && !backfillCatalogAll.length) {
        loadBackfillChatsCatalog(false).catch(() => {});
      } else if (bSub === "signal" && !signalChatOverviewCache) {
        apiJson("/api/bridges/signal/chat-config").then(renderSignalChatPanel).catch(() => {});
      }
    } else if (activeTab === "chat") {
      ensureChatHistoryRendered();
      await pingHeaderStatus({ silent: true });
    } else if (activeTab === "calendars") {
      await window.AlfredWorkspace?.loadCalendarsTab?.(activeSubtabs.calendars || "sources");
    } else if (activeTab === "accounts") {
      await window.AlfredLedger?.loadEReceiptsPanel?.();
    } else if (activeTab === "system") {
      const sSub = activeSubtabs.system || "telemetry";
      if (sSub === "telemetry") {
        await loadOverview();
      } else if (sSub === "models") {
        await loadGlobalTtsConfig().catch(() => {});
        window.AlfredWorkspace?.loadSttConfig?.();
      } else if (sSub === "mcp_router") {
        await loadOverview();
        window.AlfredWorkspace?.loadMcpPanel?.();
        window.AlfredWorkspace?.loadRouterExamples?.();
      } else if (sSub === "jobs") {
        window.AlfredWorkspace?.loadSchedulePanel?.();
      } else if (sSub === "agents") {
        window.AlfredWorkspace?.loadDomainAgentsPanel?.();
      } else if (sSub === "config") {
        await loadConfig();
      } else if (sSub === "backup") {
        window.AlfredExt?.loadBackupStatus?.();
        window.AlfredWorkspace?.loadSafetySnapshots?.();
      } else if (sSub === "logs") {
        await loadDockerLogs().catch(() => {});
      } else if (sSub === "audit") {
        await loadAudit();
      } else if (sSub === "cleanup") {
        await loadCleanupTab();
      }
    } else {
      await pingHeaderStatus();
    }
    window.AlfredExt?.onTabLoad?.(activeTab);
    window.AlfredWorkspace?.onTabLoad?.(activeTab, activeSubtabs[activeTab] || null);
  } catch (err) {
    showToast(`Błąd ładowania: ${err.message}`, true);
  } finally {
    if (refBtn) refBtn.classList.remove("is-busy");
  }
}

function updateLiveStatusPill(data) {
  const pill = $("#live-status-pill");
  if (!pill || !data) return;
  if (data.containers_total != null || data.containers != null) {
    lastHeaderPingMs = Date.now();
  }
  if (typeof data.debug_mode === "boolean") setDebugModeUI(data.debug_mode);
  const up = data.containers_running != null
    ? Number(data.containers_running)
    : (data.containers || []).filter((c) => c.state === "running").length;
  const tot = data.containers_total != null
    ? Number(data.containers_total)
    : (data.containers || []).length;
  const dbg = data.debug_mode ? " • 🐛 DEBUG" : "";
  const bInfo = data.llms?.bocian || {};
  const gInfo = data.llms?.gemma || {};
  const qInfo = data.llms?.["qwen-flash"] || {};
  const bOk = !!bInfo.ok;
  const gOk = !!gInfo.ok;
  const qOk = !!qInfo.ok;
  const fmtLbl = (inf) => (inf.ok ? (inf.busy ? "⚙️" : "OK") : (inf.loading ? "⏳" : "OFF"));
  const fmtTip = (name, inf) => {
    if (inf.ok) {
      const state = inf.busy ? "pracuje (wszystkie sloty zajęte)" : "wolny";
      const lat = inf.latency_ms != null ? `, ${inf.latency_ms} ms` : "";
      return `${name}: ${state}${lat}`;
    }
    if (inf.loading) return `${name}: ładowanie modelu do RAM`;
    return `${name}: ${inf.error || "wyłączony"}`;
  };
  const bLbl = fmtLbl(bInfo);
  const gLbl = fmtLbl(gInfo);
  const qPart = qOk ? (qInfo.busy ? " • Qwen ⚙️" : " • Qwen ON") : (qInfo.loading ? " • Qwen ⏳" : "");
  pill.textContent = `● ${up}/${tot} kontenerów • Bocian ${bLbl} • Gemma ${gLbl}${qPart}${dbg}`;
  pill.title = [fmtTip("Bocian", bInfo), fmtTip("Gemma", gInfo), fmtTip("Qwen-Flash", qInfo)].join(" | ");
  pill.className = "pill " + (bOk && gOk ? "pill-ok" : "pill-warn");
  if (data.active_jobs) {
    window.AlfredExt?.renderJobsTray?.(data.active_jobs);
    syncJobsFastPolling(Number(data.active_jobs.count || 0));
  }
  if (data.sidebar_badges) window.AlfredExt?.renderSidebarBadges?.(data.sidebar_badges);
  if (data.asset_version) {
    if (!loadedAssetVersion) {
      loadedAssetVersion = String(data.asset_version);
    } else if (String(data.asset_version) !== loadedAssetVersion) {
      const updBtn = $("#btn-ui-update-pill");
      if (updBtn) updBtn.classList.remove("hidden");
    }
  }
}

async function pingHeaderStatus({ silent = false, force = false } = {}) {
  if (headerPingInFlight) return;
  const now = Date.now();
  if (silent && !force && now - lastHeaderPingMs < 8000) return;
  headerPingInFlight = true;
  try {
    const st = await apiJson("/api/status/header");
    lastHeaderPingMs = Date.now();
    updateLiveStatusPill(st);
  } catch {
    if (silent) return;
    const pill = $("#live-status-pill");
    if (pill && pill.textContent.includes("Ładowanie")) {
      pill.textContent = "Błąd połączenia z API";
      pill.className = "pill pill-err";
    }
  } finally {
    headerPingInFlight = false;
  }
}

// ---------------------------------------------------------------------------
// TAB 1: FULL-FLOW WEB CHAT (SSE + localStorage persistence across reloads)
// ---------------------------------------------------------------------------

function loadChatHistory() {
  try {
    const raw = localStorage.getItem(CHAT_HISTORY_KEY);
    const parsed = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

let _chatHistSaveTimer = null;
let _chatHistPending = null;

function saveChatHistory(entries) {
  _chatHistPending = Array.isArray(entries) ? entries.slice(-CHAT_HISTORY_LIMIT) : [];
  if (_chatHistSaveTimer) return;
  _chatHistSaveTimer = setTimeout(() => {
    _chatHistSaveTimer = null;
    if (!_chatHistPending) return;
    try {
      localStorage.setItem(CHAT_HISTORY_KEY, JSON.stringify(_chatHistPending));
    } catch {
      // Ignore storage quota errors
    }
    _chatHistPending = null;
  }, 350);
}

function _trimChatDom(maxNodes = 150) {
  const wrap = $("#chat-messages");
  if (!wrap) return;
  const rows = wrap.querySelectorAll(".msg-row");
  if (rows.length > maxNodes) {
    const excess = rows.length - maxNodes;
    for (let i = 0; i < excess; i++) rows[i]?.remove();
  }
}

function saveChatPrefs() {
  updateChatContextSummary();
  try {
    localStorage.setItem(
      CHAT_PREFS_KEY,
      JSON.stringify({
        speaker: $("#chat-speaker").value,
        zone: $("#chat-zone").value,
        house_mode: $("#chat-house-mode").value,
        channel: $("#chat-channel").value,
        chat_mode: $("#chat-mode").value,
        children_present: $("#chat-children").checked,
        remote_audience: $("#chat-remote").checked,
        private_mode: $("#chat-private").checked,
        save_to_memory: $("#chat-save-memory").checked,
        voice_reply: $("#chat-voice-reply").checked,
        voice_autosend: $("#chat-voice-autosend").checked,
        enable_fillers: $("#chat-voice-fillers") ? $("#chat-voice-fillers").checked : true,
        vad_sensitivity: $("#chat-vad-sensitivity") ? $("#chat-vad-sensitivity").value : "normal",
        continuous_followup: !!$("#chat-continuous-followup")?.checked,
        continuous_bargein: !!$("#chat-continuous-bargein")?.checked,
        continuous_transcript: $("#chat-continuous-transcript") ? !!$("#chat-continuous-transcript").checked : true,
      })
    );
  } catch {
    // ignore
  }
}

function restoreChatPrefsAndHistory() {
  try {
    const prefs = JSON.parse(localStorage.getItem(CHAT_PREFS_KEY) || "null");
    if (prefs && typeof prefs === "object") {
      if (prefs.speaker) $("#chat-speaker").value = prefs.speaker;
      if (prefs.zone) $("#chat-zone").value = prefs.zone;
      if (prefs.house_mode) $("#chat-house-mode").value = prefs.house_mode;
      if (prefs.channel) $("#chat-channel").value = prefs.channel;
      if (prefs.chat_mode) $("#chat-mode").value = prefs.chat_mode;
      $("#chat-children").checked = !!prefs.children_present;
      $("#chat-remote").checked = !!prefs.remote_audience;
      $("#chat-private").checked = !!prefs.private_mode;
      $("#chat-save-memory").checked = !!prefs.save_to_memory;
      $("#chat-voice-reply").checked = !!prefs.voice_reply;
      if (typeof prefs.voice_autosend === "boolean") $("#chat-voice-autosend").checked = prefs.voice_autosend;
      if (typeof prefs.enable_fillers === "boolean" && $("#chat-voice-fillers")) {
        $("#chat-voice-fillers").checked = prefs.enable_fillers;
      }
      if (prefs.vad_sensitivity && $("#chat-vad-sensitivity")) {
        $("#chat-vad-sensitivity").value = prefs.vad_sensitivity;
      }
      if (typeof prefs.continuous_followup === "boolean" && $("#chat-continuous-followup")) {
        $("#chat-continuous-followup").checked = prefs.continuous_followup;
      }
      if (typeof prefs.continuous_bargein === "boolean" && $("#chat-continuous-bargein")) {
        $("#chat-continuous-bargein").checked = prefs.continuous_bargein;
      }
      if (typeof prefs.continuous_transcript === "boolean" && $("#chat-continuous-transcript")) {
        $("#chat-continuous-transcript").checked = prefs.continuous_transcript;
      }
    }
  } catch {
    // ignore
  }
  updateChatContextSummary();
  // Defer rendering up to 100 chat bubbles + debug inspectors until the Chat tab is actually opened
  chatHistoryRendered = false;
}

function ensureChatHistoryRendered() {
  if (chatHistoryRendered) return;
  chatHistoryRendered = true;
  const history = loadChatHistory();
  if (!history.length) return;
  const wrap = $("#chat-messages");
  for (const item of history) {
    if (item.role === "user") {
      appendUserBubble(item.text, item.ctxLabel || "", { skipScroll: true });
    } else if (item.role === "alfred" && item.res) {
      const row = createAlfredBubble({ skipScroll: true });
      renderAlfredDone(row, item.res, { skipScroll: true, isHistoryRestore: true });
    } else if (item.role === "transcript") {
      appendTranscriptLine(item, { persist: false, skipScroll: true });
    } else if (item.role === "error") {
      const row = createAlfredBubble({ skipScroll: true });
      row.classList.add("denied");
      row.querySelector(".msg-bubble").textContent = item.text || "Błąd";
    }
  }
  if (wrap) wrap.scrollTop = wrap.scrollHeight;
}

function clearChatHistory() {
  chatHistoryRendered = true;
  localStorage.removeItem(CHAT_HISTORY_KEY);
  $("#chat-messages").innerHTML = `
    <div class="chat-empty">
      Historia czatu została wyczyszczona.<br />
      Wpisz polecenie lub kliknij jeden z szybkich testów powyżej.
    </div>
  `;
}

function isUnknownClusterId(speakerId) {
  return /^speaker_([1-9]\d*)$/.test(String(speakerId || "").trim().toLowerCase());
}

function unknownClusterNumber(speakerId) {
  const m = /^speaker_([1-9]\d*)$/.exec(String(speakerId || "").trim().toLowerCase());
  return m ? Number(m[1]) : null;
}

function formatClusterLabel(speakerId) {
  const n = unknownClusterNumber(speakerId);
  return n != null ? `Osoba#${n}` : String(speakerId || "").trim();
}

function speakerAccentColor(speakerId) {
  const sid = String(speakerId || "unknown").trim().toLowerCase();
  if (!sid || sid === "unknown" || sid === "guest" || sid === "gosc") return "#94a3b8";
  if (window.AlfredHousehold?.isMember?.(sid)) return window.AlfredHousehold.memberColor(sid);
  const clNum = unknownClusterNumber(sid);
  if (clNum != null) {
    const clPalette = ["#2dd4bf", "#fb7185", "#a3e635", "#fb923c", "#60a5fa", "#f472b6", "#34d399", "#facc15"];
    return clPalette[(clNum - 1) % clPalette.length];
  }
  const palette = ["#34d399", "#fb7185", "#60a5fa", "#a78bfa", "#2dd4bf", "#facc15", "#f472b6"];
  let h = 0;
  for (let i = 0; i < sid.length; i++) h = (h * 31 + sid.charCodeAt(i)) >>> 0;
  return palette[h % palette.length];
}

function appendTranscriptLine(entry, { persist = false, skipScroll = false } = {}) {
  if (persist) ensureChatHistoryRendered();
  const wrap = $("#chat-messages");
  if (!wrap) return null;
  const empty = wrap.querySelector(".chat-empty");
  if (empty) empty.remove();
  // Remove transient live listening indicator before appending/updating line
  wrap.querySelector(".msg-row.transcript-live")?.remove();

  const uid = entry.utterance_id ? String(entry.utterance_id) : "";
  const spId = String(entry.speaker || "unknown").trim().toLowerCase();
  const isCluster = isUnknownClusterId(spId);
  const spName = isCluster ? formatClusterLabel(spId) : (entry.speaker_name || spId || "Nieznany głos");
  const color = speakerAccentColor(spId);
  const timeStr = entry.time || (entry.ts ? new Date(entry.ts).toLocaleTimeString("pl-PL", { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "");
  const shortAccModel = String(entry.refine_model || "canary-1b-v2").replace(/^(?:faster-whisper|sherpa-onnx):/i, "");

  // Continuation of an open single-speaker utterance (< 4 s gap, same speaker, no wake word) -> update existing row IN PLACE!
  if (entry.merged && uid) {
    const existingRow = wrap.querySelector(`.msg-row.transcript[data-tr-uid="${CSS.escape(uid)}"]`);
    if (existingRow) {
      const textEl = existingRow.querySelector(".tr-text");
      if (textEl) textEl.textContent = entry.text || "";
      const startT = existingRow.dataset.trStartTime || existingRow.querySelector(".tr-time")?.textContent || timeStr;
      const timeEl = existingRow.querySelector(".tr-time");
      if (timeEl && timeStr && timeStr !== startT) {
        const endSec = timeStr.slice(-5);
        timeEl.textContent = `${startT}–${endSec}`;
      }
      if (entry.l1_utterance_id != null) {
        existingRow.dataset.trL1Id = String(entry.l1_utterance_id);
        const l1El = existingRow.querySelector(".tr-l1-pill");
        if (l1El) l1El.textContent = `L1 #${entry.l1_utterance_id}`;
      }
      if (entry.chunks_count != null && entry.chunks_count > 1) {
        let chEl = existingRow.querySelector(".tr-chunks-pill");
        if (!chEl) {
          chEl = document.createElement("span");
          chEl.className = "pill pill-muted tr-chunks-pill";
          const metaRight = existingRow.querySelector(".tr-meta-right");
          if (metaRight) metaRight.prepend(chEl);
        }
        chEl.textContent = `${entry.chunks_count} cz.`;
        chEl.title = "Ciągła wypowiedź jednej osoby scalona w jeden wpis L1 (przerwy < 4 s)";
      }
      if (entry.refine_pending && entry.refine_job_id) {
        existingRow.dataset.trLatestRefine = String(entry.refine_job_id);
        let badgeEl = existingRow.querySelector(".tr-refine-pill");
        if (!badgeEl) {
          badgeEl = document.createElement("span");
          const metaRight = existingRow.querySelector(".tr-meta-right");
          if (metaRight) metaRight.prepend(badgeEl);
        }
        badgeEl.className = "pill pill-muted tr-refine-pill is-pending";
        badgeEl.dataset.trRefineBadge = String(entry.refine_job_id);
        badgeEl.textContent = `⏳ ${shortAccModel}…`;
        badgeEl.title = `Trwa 2. bieg dokładnej transkrypcji dla kolejnej części (${entry.refine_model || "sherpa-onnx:canary-1b-v2"})`;
        trackSttRefinement(entry.refine_job_id, {
          rowEl: existingRow,
          ts: Number(existingRow.dataset.trTs || entry.ts || Date.now()),
          uid,
          kind: "transcript",
        });
      }
      existingRow.classList.remove("is-refined-flash");
      void existingRow.offsetWidth;
      existingRow.classList.add("is-refined-flash");
      wrap.scrollTop = wrap.scrollHeight;

      if (persist) {
        const hist = loadChatHistory();
        const hit = [...hist].reverse().find((h) => h.role === "transcript" && h.utterance_id === uid);
        if (hit) {
          hit.text = entry.text || "";
          hit.text_fast = entry.text_fast || hit.text_fast || entry.text || "";
          hit.chunks_count = entry.chunks_count || (hit.chunks_count || 1) + 1;
          if (entry.l1_utterance_id != null) hit.l1_utterance_id = entry.l1_utterance_id;
          if (entry.stt_ms != null) hit.stt_ms = entry.stt_ms;
          if (timeStr && hit.time) {
            const baseStart = String(hit.time).split("–")[0];
            if (timeStr !== baseStart) hit.time = `${baseStart}–${timeStr.slice(-5)}`;
          }
          saveChatHistory(hist);
        }
      }
      return existingRow;
    }
  }

  const bioPct = entry.bio_score != null ? Math.round(Number(entry.bio_score) * 100) : null;
  const clSamples = entry.cluster_samples != null ? Number(entry.cluster_samples) : null;
  let bioTag = "";
  if (isCluster) {
    const smpPart = clSamples != null ? ` • ${clSamples} prób.` : "";
    bioTag = entry.cluster_new
      ? `<span class="tr-bio-score">🔍 nowy${smpPart}</span>`
      : `<span class="tr-bio-score">🔍 ${bioPct != null ? `${bioPct}%` : ""}${smpPart}</span>`;
  } else if (entry.speaker_mode === "auto") {
    bioTag = entry.bio_confident
      ? `<span class="tr-bio-score">🧬 ${bioPct ?? "?"}%</span>`
      : `<span class="tr-bio-score">❓${bioPct != null ? ` ${bioPct}%` : ""}</span>`;
  } else if (entry.bio_confident && entry.bio_detected_name) {
    bioTag = `<span class="tr-bio-score">🧬 ${esc(entry.bio_detected_name)} ${bioPct ?? "?"}%</span>`;
  } else if (entry.bio_is_cluster && entry.bio_detected_name) {
    bioTag = `<span class="tr-bio-score">🔍 ${esc(entry.bio_detected_name)}${bioPct != null ? ` ${bioPct}%` : ""}</span>`;
  }

  const extraCls = entry.action === "wake_armed" || entry.action === "stop_speaking"
    ? " is-wake-event"
    : (entry.action === "wake_denied" ? " is-denied-event" : "");
  const row = document.createElement("div");
  row.className = `msg-row transcript${extraCls}`;
  row.style.setProperty("--tr-accent", color);
  if (entry.ts) row.dataset.trTs = String(entry.ts);
  if (uid) row.dataset.trUid = uid;
  row.dataset.trStartTime = timeStr.split("–")[0] || timeStr;
  if (entry.inbox_clip_id) row.dataset.trClipId = String(entry.inbox_clip_id);
  if (entry.l1_utterance_id != null) row.dataset.trL1Id = String(entry.l1_utterance_id);
  if (isCluster) row.dataset.trClusterId = spId;
  if (entry.refine_pending && entry.refine_job_id) row.dataset.trLatestRefine = String(entry.refine_job_id);

  let assignHtml = "";
  if (isCluster) {
    const opts = _personSelectOptionsHtml({ placeholder: `🔍 Przypisz ${spName} → …` });
    assignHtml = `<select class="tr-assign-sel" data-tr-assign="1" title="Przypisz cały klaster ${esc(spName)} do osoby z Katalogu (przeniesie pasywne próbki głosu i zaktualizuje wstecz L1/L2/L3/KG i ten czat)">${opts}</select>`;
  } else if (entry.inbox_clip_id || entry.l1_utterance_id != null) {
    const opts = _personSelectOptionsHtml({ placeholder: "🧬 Przypisz…" });
    assignHtml = `<select class="tr-assign-sel" data-tr-assign="1" title="Przypisz tę wypowiedź post factum do właściwej osoby (doda próbkę głosu i poprawi mówcę w L1)">${opts}</select>`;
  }

  const l1Tag = entry.l1_utterance_id != null ? ` <span class="pill pill-blue tr-l1-pill">L1 #${entry.l1_utterance_id}</span>` : "";
  const chunksTag = entry.chunks_count != null && entry.chunks_count > 1
    ? `<span class="pill pill-muted tr-chunks-pill" title="Ciągła wypowiedź jednej osoby scalona w jeden wpis L1 (przerwy < 4 s)">${entry.chunks_count} cz.</span>`
    : "";
  const sttTag = entry.stt_ms != null ? `<span class="muted-note" style="font-size:11px">${esc(entry.stt_ms)} ms</span>` : "";
  const zoneTag = entry.zone ? `<span class="muted-note" style="font-size:11px">@ ${esc(entry.zone)}</span>` : "";
  let refineBadgeHtml = "";
  if (entry.refine_pending && entry.refine_job_id) {
    refineBadgeHtml = `<span class="pill pill-muted tr-refine-pill is-pending" data-tr-refine-badge="${esc(entry.refine_job_id)}" title="Trwa 2. bieg dokładnej transkrypcji w tle (${esc(entry.refine_model || "sherpa-onnx:canary-1b-v2")})">⏳ ${esc(shortAccModel)}…</span>`;
  } else if (entry.refined) {
    const titleAttr = entry.text_fast && entry.text_fast !== entry.text
      ? `Draft: „${entry.text_fast}” → Poprawiono przez ${entry.refine_model || shortAccModel}${entry.refine_latency_ms ? ` (${entry.refine_latency_ms} ms)` : ""}`
      : `Potwierdzono w 2. biegu (${entry.refine_model || shortAccModel})`;
    const cls = entry.text_fast && entry.text_fast !== entry.text ? "pill-ok" : "pill-muted";
    const icon = entry.text_fast && entry.text_fast !== entry.text ? "✨" : "✓";
    refineBadgeHtml = `<span class="pill ${cls} tr-refine-pill" title="${esc(titleAttr)}">${icon} ${esc(shortAccModel)}</span>`;
  }

  const spNameEl = isCluster
    ? `<button type="button" class="tr-speaker-name tr-cluster-link" data-open-cluster="${esc(spId)}" title="Otwórz profil ${esc(spName)} w Biometrii głosu (odsłuch pasywnych próbek i przypisanie wstecz)">${esc(spName)}</button>`
    : `<span class="tr-speaker-name">${esc(spName)}</span>`;

  row.innerHTML = `
    <div class="tr-line">
      <span class="tr-time">${esc(timeStr)}</span>
      <span class="tr-speaker"><span class="tr-speaker-dot"></span>${spNameEl} ${bioTag}</span>
      <span class="tr-text">${esc(entry.text || "")}</span>
      <span class="tr-meta-right">
        ${chunksTag}
        ${refineBadgeHtml}
        <span class="pill ${esc(entry.pill_class || "pill-muted")}">${esc(entry.badge || "👂 Tło")}</span>${l1Tag}
        ${zoneTag}
        ${sttTag}
        ${assignHtml}
      </span>
    </div>
  `;
  wrap.appendChild(row);
  if (!skipScroll) wrap.scrollTop = wrap.scrollHeight;

  if (entry.refine_pending && entry.refine_job_id) {
    trackSttRefinement(entry.refine_job_id, { rowEl: row, ts: entry.ts || Date.now(), uid, kind: "transcript" });
  }

  if (persist) {
    const hist = loadChatHistory();
    hist.push({
      role: "transcript",
      ts: entry.ts || Date.now(),
      time: timeStr,
      utterance_id: uid || null,
      chunks_count: entry.chunks_count || 1,
      speaker: spId,
      speaker_name: spName,
      speaker_mode: entry.speaker_mode || "auto",
      bio_score: entry.bio_score ?? null,
      bio_confident: !!entry.bio_confident,
      bio_is_cluster: !!(isCluster || entry.bio_is_cluster),
      bio_detected_name: entry.bio_detected_name || null,
      cluster_new: !!entry.cluster_new,
      cluster_samples: clSamples,
      text: entry.text || "",
      text_fast: entry.text_fast || null,
      refined: !!entry.refined,
      refine_model: entry.refine_model || null,
      refine_latency_ms: entry.refine_latency_ms ?? null,
      action: entry.action || "ambient_ignored",
      badge: entry.badge || "👂 Tło",
      pill_class: entry.pill_class || "pill-muted",
      zone: entry.zone || "",
      stt_ms: entry.stt_ms ?? null,
      inbox_clip_id: entry.inbox_clip_id || null,
      l1_utterance_id: entry.l1_utterance_id ?? null,
    });
    saveChatHistory(hist);
  }
  return row;
}

function applyRetroactiveClusterRenameInChat(clusterId, targetPersonId, targetDisplayName) {
  const cid = String(clusterId || "").trim().toLowerCase();
  if (!cid) return;
  const color = speakerAccentColor(targetPersonId);
  $$(`#chat-messages .msg-row.transcript[data-tr-cluster-id="${CSS.escape(cid)}"]`).forEach((row) => {
    delete row.dataset.trClusterId;
    row.style.setProperty("--tr-accent", color);
    const nameEl = row.querySelector(".tr-speaker-name");
    if (nameEl) {
      const spSpan = document.createElement("span");
      spSpan.className = "tr-speaker-name";
      spSpan.textContent = targetDisplayName;
      nameEl.replaceWith(spSpan);
    }
    const bioEl = row.querySelector(".tr-bio-score");
    if (bioEl) bioEl.textContent = "🧬 przypisano wstecz";
    const selEl = row.querySelector("[data-tr-assign]");
    if (selEl) selEl.remove();
  });
  const hist = loadChatHistory();
  let changed = false;
  for (const h of hist) {
    if (h.role === "transcript" && String(h.speaker || "").trim().toLowerCase() === cid) {
      h.speaker = targetPersonId;
      h.speaker_name = targetDisplayName;
      h.bio_confident = true;
      h.bio_is_cluster = false;
      changed = true;
    }
  }
  if (changed) saveChatHistory(hist);
}

function trackSttRefinement(jobId, meta) {
  if (!jobId) return;
  pendingSttRefines.set(String(jobId), { ...meta, startedAt: Date.now() });
  if (!sttRefinePollTimer) {
    sttRefinePollTimer = setInterval(() => {
      pollPendingSttRefines().catch(() => {});
    }, 700);
  }
}

async function pollPendingSttRefines() {
  if (!pendingSttRefines.size) {
    if (sttRefinePollTimer) { clearInterval(sttRefinePollTimer); sttRefinePollTimer = null; }
    return;
  }
  // Drop stale jobs older than 60 s
  const now = Date.now();
  for (const [jid, meta] of Array.from(pendingSttRefines.entries())) {
    if (now - (meta.startedAt || 0) > 60000) pendingSttRefines.delete(jid);
  }
  const ids = Array.from(pendingSttRefines.keys());
  if (!ids.length) {
    if (sttRefinePollTimer) { clearInterval(sttRefinePollTimer); sttRefinePollTimer = null; }
    return;
  }
  const data = await apiJson(`/api/audio/stt/refinements?ids=${encodeURIComponent(ids.join(","))}`);
  const jobs = data.jobs || {};
  let histDirty = false;
  const hist = loadChatHistory();

  for (const jid of ids) {
    const job = jobs[jid];
    if (!job || job.status === "pending") continue;
    const meta = pendingSttRefines.get(jid);
    pendingSttRefines.delete(jid);
    if (!meta) continue;
    const row = meta.rowEl;
    const badgeEl = row?.querySelector(`[data-tr-refine-badge="${CSS.escape(jid)}"]`) || row?.querySelector(".tr-refine-pill");
    const shortModel = String(job.model || "canary-1b-v2").replace(/^(?:faster-whisper|sherpa-onnx):/i, "");

    const finalRefinedText = job.full_text_refined || job.text_refined;
    const finalFastText = job.full_fast_text || job.fast_text;
    const isLatestForRow = !row || !row.dataset.trLatestRefine || row.dataset.trLatestRefine === jid;

    if (job.status === "done" && finalRefinedText) {
      if (row) {
        const textEl = row.querySelector(".tr-text");
        if (textEl && (job.changed || textEl.textContent !== finalRefinedText)) {
          textEl.textContent = finalRefinedText;
          row.classList.remove("is-refined-flash");
          void row.offsetWidth;
          row.classList.add("is-refined-flash");
        }
        if (badgeEl && isLatestForRow) {
          badgeEl.classList.remove("is-pending", "pill-muted", "pill-ok");
          badgeEl.classList.add(job.changed ? "pill-ok" : "pill-muted");
          badgeEl.textContent = job.changed ? `✨ ${shortModel}` : `✓ ${shortModel}`;
          badgeEl.title = job.changed
            ? `Draft: „${finalFastText}” → Poprawiono w 2. biegu przez ${job.model} (${job.latency_ms} ms)`
            : `Potwierdzono w 2. biegu przez ${job.model} (${job.latency_ms} ms)`;
        }
      }
      if (meta.uid || meta.ts) {
        const hit = [...hist].reverse().find(
          (h) => h.role === "transcript" && ((meta.uid && h.utterance_id === meta.uid) || (meta.ts && h.ts === meta.ts))
        );
        if (hit) {
          hit.text_fast = finalFastText || hit.text;
          hit.text = finalRefinedText;
          hit.refined = true;
          hit.refine_model = job.model;
          hit.refine_latency_ms = job.latency_ms;
          histDirty = true;
        }
      }
    } else if (badgeEl && isLatestForRow) {
      badgeEl.remove();
    }
  }
  if (histDirty) saveChatHistory(hist);
  if (!pendingSttRefines.size && sttRefinePollTimer) {
    clearInterval(sttRefinePollTimer);
    sttRefinePollTimer = null;
  }
}

function appendUserBubble(text, ctxLabel, { skipScroll = false } = {}) {
  const wrap = $("#chat-messages");
  const empty = wrap.querySelector(".chat-empty");
  if (empty) empty.remove();
  wrap.querySelector(".msg-row.transcript-live")?.remove();
  const row = document.createElement("div");
  row.className = "msg-row user";
  row.dataset.userQuestion = text;
  row.innerHTML = `<div class="msg-bubble">${esc(text)}</div><div class="msg-meta"><span class="pill pill-muted">${esc(ctxLabel)}</span><button type="button" class="btn-speak-msg" data-chat-replay-q="${esc(text)}" title="Uruchom to pytanie ponownie z obecnymi ustawieniami i porównaj wynik (Before/After Diff)">🔁 Replay</button></div>`;
  wrap.appendChild(row);
  _trimChatDom();
  if (!skipScroll) wrap.scrollTop = wrap.scrollHeight;
}

function createAlfredBubble({ skipScroll = false } = {}) {
  const wrap = $("#chat-messages");
  const row = document.createElement("div");
  row.className = "msg-row alfred";
  row.innerHTML = `
    <div class="msg-bubble"><span class="muted-note">Przetwarzanie przez pełny flow Alfreda…</span></div>
    <div class="msg-meta"></div>
    <div class="msg-extra"></div>
  `;
  wrap.appendChild(row);
  _trimChatDom();
  if (!skipScroll) wrap.scrollTop = wrap.scrollHeight;
  return row;
}

function renderDebugInspectorLazyShell(dbg) {
  if (!dbg) return "";
  const tm = dbg.timings_ms || {};
  const rt = dbg.router || {};
  const ctx = dbg.context_injected || {};
  const l3Allowed = ctx.l3_allowed || [];
  const l3Withheld = ctx.l3_withheld || [];
  const msgHits = ctx.messages_archive || [];
  const pastL2Hits = dbg.past_l2_hits || [];
  const summaryLabel = `🐛 Debug Inspector: ${esc(rt.final_route || dbg.router_target || "?")} • ${esc(tm.total_ms ?? "?")} ms • L3 ${l3Allowed.length}/${ctx.l3_candidates_total ?? l3Allowed.length}${l3Withheld.length ? ` (ukryte: ${l3Withheld.length})` : ""} • Czaty: ${msgHits.length} • L2: ${pastL2Hits.length}`;
  return `<details class="debug-card" data-lazy-debug="1"><summary>${summaryLabel}</summary><div class="dbg-lazy-body muted-note mt-4">Rozwiń, aby wyrenderować szczegóły debugowania…</div></details>`;
}

function renderDebugInspector(dbg) {
  const tm = dbg.timings_ms || {};
  const priv = dbg.privacy || {};
  const rt = dbg.router || {};
  const pii = dbg.pii || {};
  const ctx = dbg.context_injected || {};
  const llm = dbg.llm || {};

  const timingPairs = [
    ["Embed", tm.embed_ms],
    ["Szuk. L3", tm.l3_search_ms],
    ["Bramka L2", tm.past_l2_gate_ms],
    ["Kontekst", tm.context_fetch_ms],
    ["Router", tm.router_ms],
    ["PII", tm.pii_ms],
    ["LLM TTFT", tm.llm_ttft_ms],
    ["LLM Razem", tm.llm_total_ms],
    tm.memory_save_ms ? ["Zapis L1", tm.memory_save_ms] : null,
    ["TOTAL", tm.total_ms],
  ].filter((x) => x && x[1] !== undefined && x[1] !== null);
  const timingsHtml = timingPairs.length
    ? `<div class="dbg-section">
         <div class="dbg-sec-title">⏱️ Czasy etapów pipeline (ms)</div>
         <div class="dbg-pills">${timingPairs.map(([k, v]) => `<span class="pill pill-muted">${esc(k)}: <strong>${esc(v)} ms</strong></span>`).join("")}</div>
       </div>`
    : "";

  const scopesHtml = (priv.allowed_scopes || []).length
    ? priv.allowed_scopes.map((s) => scopePillHtml(s)).join(" ")
    : '<span class="pill pill-err">brak (tylko bez kontekstu)</span>';
  const privHtml = `<div class="dbg-section">
    <div class="dbg-sec-title">🛡️ Prywatność i uprawnione zakresy</div>
    <div class="dbg-pills">
      <span class="pill pill-blue">${esc(priv.house_mode || "—")}</span>
      <span class="pill pill-muted">kanał: ${esc(priv.channel || dbg.channel || "public")}</span>
      <span class="pill ${priv.allow_cloud ? "pill-ok" : "pill-warn"}">chmura: ${priv.allow_cloud ? "TAK" : "NIE"}</span>
      <span class="pill ${priv.allow_recording ? "pill-ok" : "pill-warn"}">zapis L1: ${priv.allow_recording ? "TAK" : "BLOK"}</span>
    </div>
    <div class="mt-4"><span class="muted-note">Dostępne zakresy:</span> ${scopesHtml}</div>
    <div class="muted-note mt-4">Obecni: ${esc((priv.present_ids || []).join(", ") || "—")} • LLM: <code>${esc(llm.backend || "—")} / ${esc(llm.model_used || "—")}</code> (${llm.sentences_count ?? 0} zd., ${llm.chars_count ?? 0} zn.)</div>
  </div>`;

  const probs = rt.probabilities || dbg.router_probabilities || {};
  const probRows = Object.entries(probs)
    .sort((a, b) => Number(b[1]) - Number(a[1]))
    .map(([cls, val]) => {
      const pct = Math.max(0, Math.min(100, Math.round(Number(val) * 100)));
      return `<div class="dbg-prob-row">
        <code>${esc(cls)}</code>
        <div class="dbg-prob-bar"><div class="dbg-prob-fill" style="width:${pct}%"></div></div>
        <span>${pct}%</span>
      </div>`;
    }).join("");
  const downgrades = (rt.downgrade_reasons || []).length
    ? `<div class="mt-4"><span class="muted-note">Wymuszenie lokalne:</span> ${rt.downgrade_reasons.map((r) => `<span class="pill pill-warn">${esc(r)}</span>`).join(" ")}</div>`
    : "";
  const routerHtml = `<div class="dbg-section">
    <div class="dbg-sec-title">🧭 Router L1 (${esc(rt.embedder || (dbg.router_semantic_active ? "E5" : "lexical"))})</div>
    <div class="muted-note">Wstępnie: <code>${esc(rt.pre_target || dbg.router_target || "—")}</code> → Finalnie: <code>${esc(rt.final_route || "—")}</code> (pewność ${esc(rt.confidence ?? dbg.router_confidence ?? "—")})</div>
    <div class="muted-note mt-4">${esc(rt.reason || dbg.router_reason || "")}</div>
    ${probRows}
    ${downgrades}
  </div>`;

  const piiTagsHtml = (pii.masked_tags || []).length
    ? pii.masked_tags.map((t) => `<span class="pill pill-warn">${esc(t)}</span>`).join(" ")
    : '<span class="pill pill-ok">0 PII do maskowania</span>';
  const pastGatePill = dbg.past_l2_triggered
    ? `<span class="pill pill-blue">🕰️ Past-L2: TAK (score ${esc(dbg.past_l2_score ?? "—")})</span>`
    : `<span class="pill pill-muted">🕰️ Past-L2: NIE (${esc(dbg.past_l2_score ?? "—")})</span>`;
  const piiHtml = `<div class="dbg-section">
    <div class="dbg-sec-title">🕶️ PII Scrubber &amp; Bramka Past-L2</div>
    <div class="dbg-pills">${piiTagsHtml} ${pastGatePill}</div>
    ${pii.changed ? `<div class="muted-note mt-4">Po anonimizacji (dla chmury): <code>${esc(pii.scrubbed_query)}</code></div>` : ""}
    <div class="muted-note mt-4">Powód bramki L2: ${esc(dbg.past_l2_reason || "—")}</div>
  </div>`;

  const l3Allowed = ctx.l3_allowed || dbg.l3_facts || [];
  const l3Withheld = ctx.l3_withheld || [];
  const pastL2Hits = dbg.past_l2_hits || [];
  const msgHits = ctx.messages_archive || [];
  const digHits = ctx.digests || [];

  const ctxParts = [];
  if (l3Allowed.length) {
    ctxParts.push(`<div class="dbg-sec-title mt-8">✅ Wstrzyknięte fakty L3 (${l3Allowed.length} z ${ctx.l3_candidates_total ?? l3Allowed.length})</div>
      <div class="dbg-item-list">${l3Allowed.map((f) => `<div class="dbg-item ${f.is_vault ? "is-vault" : ""}">
        ${scopePillHtml(f.scope, f.flags)} <span class="pill pill-blue">${esc(f.category)}</span>
        <span class="muted-note">#${esc(f.id)}${f.owner_id ? ` • właściciel: ${esc(f.owner_id)}` : ""}</span>
        <div class="mt-4">${esc(f.content)}</div>
      </div>`).join("")}</div>`);
  }
  if (l3Withheld.length) {
    ctxParts.push(`<div class="dbg-sec-title mt-8">🚫 Fakty L3 wstrzymane przez politykę prywatności (${l3Withheld.length})</div>
      <div class="dbg-item-list">${l3Withheld.map((f) => `<div class="dbg-item is-withheld">
        ${scopePillHtml(f.scope, f.flags)} <span class="pill pill-err">powód: ${esc(f.reason)}</span>
        <div class="mt-4">${esc(f.content)}</div>
      </div>`).join("")}</div>`);
  }
  if (pastL2Hits.length) {
    ctxParts.push(`<div class="dbg-sec-title mt-8">🕰️ Trafienia archiwalnych wątków L2 (${pastL2Hits.length})</div>
      <div class="dbg-item-list">${pastL2Hits.map((h) => `<div class="dbg-item ${String(h.scope || "").startsWith("PRIVATE:") ? "is-vault" : ""}">
        ${scopePillHtml(h.scope)} <code>${esc(h.zone)}</code> <strong>${esc(h.topic)}</strong>
        ${h.summary ? `<div class="muted-note mt-4">${esc(h.summary)}</div>` : ""}
      </div>`).join("")}</div>`);
  }
  if (msgHits.length) {
    ctxParts.push(`<div class="dbg-sec-title mt-8">💬 Dopasowane wiadomości z komunikatorów (${msgHits.length})</div>
      <div class="dbg-item-list">${msgHits.map((m) => `<div class="dbg-item ${String(m.scope || "").startsWith("PRIVATE:") ? "is-vault" : ""}">
        ${scopePillHtml(m.scope)} <span class="pill pill-purple">${esc(m.platform)}</span> <strong>${esc(m.chat_name)}</strong> (${esc(m.sender_name)})
        <div class="mt-4">${esc(m.content)}</div>
      </div>`).join("")}</div>`);
  }
  if (digHits.length) {
    ctxParts.push(`<div class="dbg-sec-title mt-8">📝 Streszczenia czatów (${digHits.length})</div>
      <div class="dbg-item-list">${digHits.map((d) => `<div class="dbg-item">
        ${scopePillHtml(d.scope)} <strong>${esc(d.platform)}: ${esc(d.chat_name)}</strong> — ${esc(d.summary)}
      </div>`).join("")}</div>`);
  }

  const promptPreviewHtml = ctx.prompt_facts_preview
    ? `<details class="dbg-nested"><summary>📄 Podgląd bloku faktów wstrzykniętego do promptu LLM</summary><pre>${esc(ctx.prompt_facts_preview)}</pre></details>`
    : "";

  const summaryLabel = `🐛 Debug Inspector: ${esc(rt.final_route || dbg.router_target || "?")} • ${esc(tm.total_ms ?? "?")} ms • L3 ${l3Allowed.length}/${ctx.l3_candidates_total ?? l3Allowed.length}${l3Withheld.length ? ` (ukryte: ${l3Withheld.length})` : ""} • Czaty: ${msgHits.length} • L2: ${pastL2Hits.length}`;

  return `<details class="debug-card">
    <summary>${summaryLabel}</summary>
    ${timingsHtml}
    <div class="dbg-grid">${privHtml}${routerHtml}${piiHtml}</div>
    ${ctxParts.length ? `<div class="dbg-section mt-8">${ctxParts.join("")}</div>` : '<div class="muted-note mt-8">Brak dodatkowego kontekstu L2/L3/czatów wstrzykniętego do tego pytania.</div>'}
    ${promptPreviewHtml}
    <details class="dbg-nested"><summary>{} Surowy JSON (debug_context)</summary><pre>${esc(JSON.stringify(dbg, null, 2))}</pre></details>
  </details>`;
}

function renderAlfredDone(row, res, { skipScroll = false, isHistoryRestore = false } = {}) {
  const bubble = row.querySelector(".msg-bubble");
  const meta = row.querySelector(".msg-meta");
  const extra = row.querySelector(".msg-extra");

  if (res.denied) {
    row.classList.add("denied");
    bubble.textContent = `🚫 ${res.deny_reason}`;
  } else {
    bubble.textContent = res.text || (res.chime_confirm ? "🔔 [CHIME_CONFIRM — wykonano bez zbędnego gadania]" : "(brak tekstu odpowiedzi)");
  }

  const pills = [];
  const backendClass = res.backend === "gemini" ? "pill-purple" : (res.backend === "policy_block" ? "pill-err" : "pill-ok");
  pills.push(`<span class="pill pill-blue">Route: ${esc(res.route)}</span>`);
  const modelTag = res.model_used && res.model_used !== res.backend ? ` (${res.model_used})` : "";
  pills.push(`<span class="pill ${backendClass}">Backend: ${esc(res.backend + modelTag)}</span>`);
  pills.push(`<span class="pill pill-muted">TTFT: ${esc(res.ttft_ms)} ms • Razem: ${esc(res.total_ms)} ms</span>`);
  if (res.l3_used) pills.push(`<span class="pill pill-muted">L3 użyte: ${esc(res.l3_used)}</span>`);
  if (res.historical_l2_used) pills.push(`<span class="pill pill-blue">🕰️ Wątki L2: ${esc(res.historical_l2_used)}</span>`);
  if (res.messages_used) pills.push(`<span class="pill pill-purple">💬 Archiwum czatów: ${esc(res.messages_used)}</span>`);
  if (res.digests_used) pills.push(`<span class="pill pill-blue">📝 Streszczenia czatów: ${esc(res.digests_used)}</span>`);
  if (res.vault_used) pills.push(`<span class="pill pill-vault">🔐 Sejf użyty (100% lokalnie)</span>`);
  if (res.vault_withheld) pills.push(`<span class="pill pill-muted">🔒 Sejf ukryty w tym trybie</span>`);
  if (res.sensitive_context_downgrade) pills.push(`<span class="pill pill-warn">Fail-Safe Local</span>`);
  if (res.pii_masked && res.pii_masked.length) {
    pills.push(`<span class="pill pill-warn">PII zamaskowane: ${esc(res.pii_masked.join(", "))}</span>`);
  }
  if (res.chime_confirm) pills.push(`<span class="pill pill-ok">🔔 CHIME_CONFIRM</span>`);
  if (res.biometrics && res.biometrics.available) {
    const bio = res.biometrics;
    const pct = Math.round(Number(bio.score || 0) * 100);
    const bCls = bio.confident ? "pill-ok" : "pill-warn";
    const bLbl = bio.confident
      ? `🧬 ${bio.detected_name || bio.detected_speaker} (${pct}%)`
      : `🧬 ${bio.detected_name || "nieznany"} (${pct}%)`;
    pills.push(`<span class="pill ${bCls}" title="Lokalna biometria głosu (${esc(bio.model || "CAM++")})">${esc(bLbl)}</span>`);
  }
  if (res.filler_played) {
    const fMs = res.filler_delay_ms != null ? ` (${res.filler_delay_ms} ms)` : "";
    pills.push(`<span class="pill pill-muted" title="Anti-silence filler z pamięci RAM">💬 Filler: „${esc(res.filler_text || "Już sprawdzam.")}”${esc(fMs)}</span>`);
  }
  if (res.has_more) pills.push(`<span class="pill pill-muted">[MORE]</span>`);
  if (res.saved_to_memory) {
    pills.push(`<span class="pill pill-ok">💾 Zapisano do pamięci (L1→L2/L3)</span>`);
  } else if (res.memory_save?.requested) {
    const rMap = {
      privacy_blocked: "tryb prywatny / rozmowa zdalna",
      privacy_cmd_skipped: "komenda F16",
      wake_denied: "brak dostępu Wake",
      storage_error: "błąd zapisu",
    };
    const rLbl = rMap[res.memory_save.reason] || res.memory_save.reason || "pominięto";
    pills.push(`<span class="pill pill-warn">💾 Zapis pominięty: ${esc(rLbl)}</span>`);
  }
  if (res.blocked_tools && res.blocked_tools.length) {
    pills.push(`<span class="pill pill-err">🛑 HARD BLOCK U19: ${esc(res.blocked_tools.join(", "))}</span>`);
  }
  if (!res.denied && res.text) {
    pills.push(`<button type="button" class="btn-speak-msg" data-speak-text="${esc(res.text)}" title="Odsłuchaj przez lokalny TTS">🔊 Odsłuchaj</button>`);
    pills.push(`<button type="button" class="btn-speak-msg" data-copy-text="${esc(res.text)}" title="Kopiuj odpowiedź">📋 Kopiuj</button>`);
  }
  if (res.debug_context) {
    pills.push(`<button type="button" class="btn-speak-msg" data-chat-inspect-btn="1" title="Pokaż pełny debug w panelu bocznym Split-View">🔍 Inspektor</button>`);
  }
  const prevQForReplay = res.question || res.debug_context?.pii?.scrubbed_query || row.previousElementSibling?.dataset?.userQuestion || row.previousElementSibling?.querySelector?.(".msg-bubble")?.textContent || "";
  if (prevQForReplay) {
    pills.push(`<button type="button" class="btn-speak-msg" data-chat-replay-btn="1" title="Powtórz pytanie z aktualnym stanem pamięci/routera i porównaj różnice (Diff)">🔁 Replay &amp; Diff</button>`);
  }
  row._alfredRes = res;
  row._alfredQuestion = prevQForReplay;
  meta.innerHTML = pills.join("");

  const extras = [];
  if (res.tool_results && res.tool_results.length) {
    extras.push(`<div class="tools-card">HA tool_calls:\n${esc(JSON.stringify(res.tool_results, null, 2))}</div>`);
  }
  if (res.signal_details) {
    extras.push(`<div class="signal-card"><strong>📱 Szczegóły na Signal (---SIGNAL---):</strong>\n${esc(res.signal_details)}</div>`);
  }
  if (res.private_channel_note) {
    extras.push(`<div class="muted-note">Nota trybu prywatności: ${esc(res.private_channel_note)}</div>`);
  }
  if (res.debug_context) {
    // Render lightweight shell; full HTML + JSON.stringify builds lazily only when user opens <details>
    extras.push(renderDebugInspectorLazyShell(res.debug_context));
  }
  if (window.AlfredExt?.buildRouterFeedbackHtml && prevQForReplay && res.route && !res.denied) {
    extras.push(window.AlfredExt.buildRouterFeedbackHtml(prevQForReplay, res.route));
  }
  extra.innerHTML = extras.join("");
  if (!skipScroll) {
    $("#chat-messages").scrollTop = $("#chat-messages").scrollHeight;
  }
  if (!isHistoryRestore) {
    window.AlfredWorkspace?.onChatReplyRendered?.(row, res, prevQForReplay);
  }
}

async function sendChatMessage(question, opts = {}) {
  ensureChatHistoryRendered();
  const q = question.trim();
  if (!q) return;
  saveChatPrefs();
  if (currentChatAbort) {
    try { currentChatAbort.abort(); } catch {}
    currentChatAbort = null;
  }
  const abortCtrl = new AbortController();
  currentChatAbort = abortCtrl;
  const rawSpeakerSel = $("#chat-speaker").value;
  let effectiveSpeaker = rawSpeakerSel;
  let effBiometrics = opts.biometrics || null;
  let speakerSourceTag = "";

  if (opts.resolvedSpeaker) {
    effectiveSpeaker = opts.resolvedSpeaker;
  } else if (pendingVoiceBiometrics && pendingVoiceBiometrics.text === q) {
    if (rawSpeakerSel === "auto") effectiveSpeaker = pendingVoiceBiometrics.speaker;
    if (!effBiometrics) effBiometrics = pendingVoiceBiometrics.biometrics;
    pendingVoiceBiometrics = null;
  } else if (rawSpeakerSel === "auto") {
    // Typed manually on keyboard while Auto is selected (no voice audio) -> graceful fallback
    effectiveSpeaker = lastBiometricSpeaker || "przemek";
    speakerSourceTag = `⌨️ klawiatura → ${effectiveSpeaker}`;
  }

  if (effBiometrics && effBiometrics.available) {
    const pct = Math.round(Number(effBiometrics.score || 0) * 100);
    if (rawSpeakerSel === "auto") {
      speakerSourceTag = effBiometrics.confident
        ? `🧬 Auto → ${effBiometrics.detected_name || effectiveSpeaker} (${pct}%)`
        : `🧬 Auto → ${effBiometrics.detected_name || "Nieznany"} (${pct}%)`;
    } else if (effBiometrics.confident) {
      speakerSourceTag = `🧬 głos: ${effBiometrics.detected_name || effBiometrics.detected_speaker} (${pct}%)`;
    }
  }

  const payload = {
    question: q,
    speaker: effectiveSpeaker,
    zone: $("#chat-zone").value,
    house_mode: $("#chat-house-mode").value,
    channel: $("#chat-channel").value,
    chat_mode: $("#chat-mode").value,
    children_present: $("#chat-children").checked,
    remote_audience: $("#chat-remote").checked,
    private_mode: $("#chat-private").checked,
    save_to_memory: $("#chat-save-memory").checked,
    voice_reply: $("#chat-voice-reply").checked,
    enable_fillers: $("#chat-voice-fillers") ? $("#chat-voice-fillers").checked : true,
    biometrics: effBiometrics,
    refine_job_id: opts.refineJobId || null,
    inbox_clip_id: opts.inboxClipId || null,
  };
  audioQueue.unlock();
  if (!opts.keepQueue) audioQueue.stop();
  const memTag = payload.save_to_memory ? " • 💾 pamięć ON" : "";
  const chTag = payload.channel === "private" ? " • 🔒 1:1" : "";
  const vTag = payload.voice_reply ? " • 🔊 głos" : "";
  const wakeTag = opts.wakeTag ? ` • ${opts.wakeTag}` : "";
  const bioTag = speakerSourceTag ? ` • ${speakerSourceTag}` : "";
  const ctxLabel = `${payload.speaker} @ ${payload.zone} • ${payload.house_mode}${chTag} • ${payload.chat_mode}${memTag}${vTag}${bioTag}${wakeTag}`;
  appendUserBubble(q, ctxLabel);
  const hist = loadChatHistory();
  hist.push({ role: "user", text: q, ctxLabel, request: payload, ts: Date.now() });
  saveChatHistory(hist);

  const row = createAlfredBubble();
  const bubble = row.querySelector(".msg-bubble");
  const sendBtn = $("#chat-send");
  sendBtn.disabled = true;
  if (typeof homeListener !== "undefined" && homeListener.active) {
    homeListener.onChatTurnStart();
  }
  let anyAudioQueued = false;

  try {
    const res = await fetch("/api/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: abortCtrl.signal,
    });
    if (!res.ok || !res.body) {
      throw new Error(`HTTP ${res.status}`);
    }
    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    let streamed = [];

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      const parts = buf.split("\n\n");
      buf = parts.pop() || "";
      for (const block of parts) {
        let evName = "message";
        let dataStr = "";
        for (const line of block.split("\n")) {
          if (line.startsWith("event:")) evName = line.slice(6).trim();
          else if (line.startsWith("data:")) dataStr += line.slice(5).trim();
        }
        if (!dataStr) continue;
        const parsed = JSON.parse(dataStr);
        if (evName === "sentence") {
          streamed.push(parsed.sentence);
          bubble.textContent = streamed.join(" ");
          $("#chat-messages").scrollTop = $("#chat-messages").scrollHeight;
        } else if (evName === "filler") {
          if (parsed.wav_b64) {
            anyAudioQueued = true;
            audioQueue.enqueueBase64Wav(parsed.wav_b64);
          }
          if (!streamed.length && parsed.text) {
            bubble.innerHTML = `<span class="filler-live">💬 „${esc(parsed.text)}”</span> <span class="muted-note">przygotowuję odpowiedź…</span>`;
            $("#chat-messages").scrollTop = $("#chat-messages").scrollHeight;
          }
        } else if (evName === "audio") {
          if (parsed.wav_b64) {
            anyAudioQueued = true;
            audioQueue.enqueueBase64Wav(parsed.wav_b64);
          }
        } else if (evName === "done") {
          renderAlfredDone(row, parsed);
          const h2 = loadChatHistory();
          h2.push({ role: "alfred", res: parsed, ts: Date.now() });
          saveChatHistory(h2);
        } else if (evName === "error") {
          row.classList.add("denied");
          bubble.textContent = `Błąd: ${parsed.error}`;
          const h2 = loadChatHistory();
          h2.push({ role: "error", text: `Błąd: ${parsed.error}`, ts: Date.now() });
          saveChatHistory(h2);
        }
      }
    }
  } catch (err) {
    if (err && err.name === "AbortError") {
      bubble.innerHTML = `<span class="muted-note">⏹️ Przerwano (barge-in)</span>`;
    } else {
      row.classList.add("denied");
      bubble.textContent = `Błąd połączenia: ${err.message}`;
      const h2 = loadChatHistory();
      h2.push({ role: "error", text: `Błąd połączenia: ${err.message}`, ts: Date.now() });
      saveChatHistory(h2);
    }
  } finally {
    if (currentChatAbort === abortCtrl) currentChatAbort = null;
    sendBtn.disabled = false;
    if (typeof homeListener !== "undefined" && homeListener.active) {
      homeListener.onChatTurnFinished(anyAudioQueued);
    }
  }
}

async function speakTextNow(text) {
  const clean = (text || "").trim();
  if (!clean) return;
  audioQueue.unlock();
  audioQueue.stop();
  try {
    const res = await apiJson("/api/audio/tts", {
      method: "POST",
      body: JSON.stringify({ text: clean }),
    });
    if (res.wav_b64) audioQueue.enqueueBase64Wav(res.wav_b64);
  } catch (err) {
    showToast(`Błąd syntezy TTS: ${err.message}`, true);
  }
}

function cleanupMicResources() {
  if (micTimer) { clearInterval(micTimer); micTimer = null; }
  if (micRafId) { cancelAnimationFrame(micRafId); micRafId = null; }
  if (micAudioCtx) { try { micAudioCtx.close(); } catch {} micAudioCtx = null; }
  if (micStream) {
    micStream.getTracks().forEach((tr) => tr.stop());
    micStream = null;
  }
  micRecorder = null;
  const btn = $("#btn-chat-mic");
  if (btn) {
    btn.classList.remove("recording");
    btn.innerHTML = '🎙️ Mów <kbd>Spacja</kbd>';
  }
  const bar = $("#mic-status-bar");
  if (bar) bar.classList.add("hidden");
  const fill = $("#mic-vu-fill");
  if (fill) fill.style.width = "4%";
}

async function toggleMicRecording(cancelOnly = false) {
  if (micRecorder && micRecorder.state === "recording") {
    micCancelled = !!cancelOnly;
    micRecorder.stop();
    return;
  }
  if (cancelOnly) return;
  if (homeListener.active) {
    homeListener.stop();
  }

  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    showToast("Przeglądarka wymaga HTTPS (https://172.23.0.7:8444) do obsługi mikrofonu", true);
    return;
  }
  audioQueue.unlock();
  // Barge-in: immediately stop Alfred if currently speaking
  audioQueue.stop();
  micCancelled = false;

  try {
    micStream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
  } catch (err) {
    showToast(`Brak dostępu do mikrofonu: ${err.message}`, true);
    return;
  }

  const mime = ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus", "audio/mp4"].find(
    (m) => typeof MediaRecorder !== "undefined" && MediaRecorder.isTypeSupported && MediaRecorder.isTypeSupported(m)
  ) || "";
  micChunks = [];
  micRecorder = mime ? new MediaRecorder(micStream, { mimeType: mime }) : new MediaRecorder(micStream);
  micRecorder.ondataavailable = (ev) => {
    if (ev.data && ev.data.size > 0) micChunks.push(ev.data);
  };
  micRecorder.onstop = async () => {
    const wasCancelled = micCancelled;
    const blob = new Blob(micChunks, { type: micRecorder?.mimeType || "audio/webm" });
    cleanupMicResources();
    if (wasCancelled || blob.size < 400) {
      if (wasCancelled) showToast("Nagrywanie anulowane");
      return;
    }
    const bar = $("#mic-status-bar");
    const txtEl = $("#mic-status-text");
    if (bar && txtEl) {
      bar.classList.remove("hidden");
      txtEl.textContent = "🎙️ Rozpoznawanie mowy (Polski STT: Parakeet + fallback Whisper PL)…";
    }
    try {
      const b64 = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => {
          const s = String(reader.result || "");
          const idx = s.indexOf(",");
          resolve(idx >= 0 ? s.slice(idx + 1) : s);
        };
        reader.onerror = () => reject(new Error("Błąd odczytu nagrania"));
        reader.readAsDataURL(blob);
      });
      const res = await apiJson("/api/audio/stt", {
        method: "POST",
        body: JSON.stringify({ audio_b64: b64, mime: blob.type, zone: $("#chat-zone")?.value || "biuro" }),
      });
      if (bar) bar.classList.add("hidden");
      const recognized = (res.text || "").trim();
      if (!recognized) {
        showToast("Nie wykryto mowy w nagraniu — spróbuj ponownie", true);
        return;
      }
      $("#chat-input").value = recognized;
      const rescueTag = res.fallback_used ? " • 🛡️ Whisper PL" : "";
      const bio = res.biometrics || null;
      let bioToast = "";
      let resolvedSp = null;
      if (bio && bio.available) {
        const pct = Math.round(Number(bio.score || 0) * 100);
        if (bio.confident && bio.detected_speaker && bio.detected_speaker !== "unknown") {
          lastBiometricSpeaker = bio.detected_speaker;
          bioToast = ` • 🧬 ${bio.detected_name || bio.detected_speaker} (${pct}%)`;
        } else if ($("#chat-speaker").value === "auto") {
          bioToast = ` • 🧬 ${bio.detected_name || "Nieznany głos"} (${pct}%)`;
        }
        if ($("#chat-speaker").value === "auto") {
          resolvedSp = bio.detected_speaker || "unknown";
          updateChatContextSummary();
        }
      }
      showToast(`Rozpoznano (${res.stt_ms} ms${rescueTag}${bioToast}): „${recognized.slice(0, 60)}”`);
      if ($("#chat-voice-autosend").checked) {
        $("#chat-input").value = "";
        await sendChatMessage(recognized, { resolvedSpeaker: resolvedSp, biometrics: bio });
      } else {
        pendingVoiceBiometrics = { text: recognized, speaker: resolvedSp || $("#chat-speaker").value, biometrics: bio };
        $("#chat-input").focus();
      }
    } catch (err) {
      if (bar) bar.classList.add("hidden");
      showToast(`Błąd STT: ${err.message}`, true);
    }
  };

  // Live VU level bar via Web Audio AnalyserNode
  try {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (AudioCtx) {
      micAudioCtx = new AudioCtx();
      const src = micAudioCtx.createMediaStreamSource(micStream);
      const analyser = micAudioCtx.createAnalyser();
      analyser.fftSize = 256;
      src.connect(analyser);
      const dataArr = new Uint8Array(analyser.frequencyBinCount);
      const tickVu = () => {
        if (!micRecorder || micRecorder.state !== "recording") return;
        analyser.getByteTimeDomainData(dataArr);
        let sum = 0;
        for (let i = 0; i < dataArr.length; i++) {
          const v = (dataArr[i] - 128) / 128;
          sum += v * v;
        }
        const rms = Math.sqrt(sum / dataArr.length);
        const pct = Math.min(100, Math.max(4, Math.round(rms * 420)));
        const fill = $("#mic-vu-fill");
        if (fill) fill.style.width = `${pct}%`;
        micRafId = requestAnimationFrame(tickVu);
      };
      micRafId = requestAnimationFrame(tickVu);
    }
  } catch {
    // VU meter is optional visual polish
  }

  micStartMs = Date.now();
  if (document.activeElement === $("#chat-input")) $("#chat-input")?.blur();
  const btn = $("#btn-chat-mic");
  const bar = $("#mic-status-bar");
  const txtEl = $("#mic-status-text");
  btn.classList.add("recording");
  btn.textContent = "⏹️ 0:00";
  if (bar && txtEl) {
    bar.classList.remove("hidden");
    txtEl.textContent = "🎙️ Nagrywam… mów do mikrofonu (Spacja lub ⏹️ aby wysłać, Esc aby anulować)";
  }
  micTimer = setInterval(() => {
    const sec = Math.floor((Date.now() - micStartMs) / 1000);
    const mm = Math.floor(sec / 60);
    const ss = String(sec % 60).padStart(2, "0");
    btn.textContent = `⏹️ ${mm}:${ss}`;
    if (sec >= 45 && micRecorder && micRecorder.state === "recording") {
      micRecorder.stop();
    }
  }, 250);

  micRecorder.start(250);
}

// ---------------------------------------------------------------------------
// Continuous Home Listening Mode (Browser 16 kHz VAD + 450 ms Pre-Roll + Wake Word "Alfred")
// Mirrors real home AudioGateway + VoiceWorker 1:1 (chime ack, armed window, fillers, echo guard)
// ---------------------------------------------------------------------------

function encodePcm16MonoWavBase64(int16Chunks, sampleRate = 16000) {
  let totalSamples = 0;
  for (const c of int16Chunks) totalSamples += c.length;
  const dataBytes = totalSamples * 2;
  const buf = new ArrayBuffer(44 + dataBytes);
  const view = new DataView(buf);
  const writeStr = (off, s) => { for (let i = 0; i < s.length; i++) view.setUint8(off + i, s.charCodeAt(i)); };
  writeStr(0, "RIFF");
  view.setUint32(4, 36 + dataBytes, true);
  writeStr(8, "WAVE");
  writeStr(12, "fmt ");
  view.setUint32(16, 16, true); // PCM chunk size
  view.setUint16(20, 1, true);  // PCM format
  view.setUint16(22, 1, true);  // mono
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  writeStr(36, "data");
  view.setUint32(40, dataBytes, true);
  const dst = new Int16Array(buf, 44, totalSamples);
  let offset = 0;
  for (const c of int16Chunks) {
    dst.set(c, offset);
    offset += c.length;
  }
  const bytes = new Uint8Array(buf);
  let bin = "";
  const step = 0x8000;
  for (let i = 0; i < bytes.length; i += step) {
    bin += String.fromCharCode.apply(null, bytes.subarray(i, Math.min(i + step, bytes.length)));
  }
  return btoa(bin);
}

const VAD_PRESETS = {
  high:   { minRms: 0.010, snrRatio: 2.0, maxZcr: 0.45 },
  normal: { minRms: 0.016, snrRatio: 2.4, maxZcr: 0.45 },
  low:    { minRms: 0.026, snrRatio: 3.0, maxZcr: 0.45 },
};

const homeListener = {
  active: false,
  stream: null,
  audioCtx: null,
  sourceNode: null,
  filterNode: null,
  workletNode: null,
  processorNode: null,
  workletUrl: null,
  ackWavB64: null,

  // 16 kHz resampler & 30 ms (480 samples) frame accumulator
  targetRate: 16000,
  frameSize: 480,
  resamplePos: 0,
  resampleTail: null,
  frameBuf: new Int16Array(480),
  frameFill: 0,

  // AdaptiveEnergyVAD + SpeechSegmenter state (exact match to audio/vad.py)
  noiseFloor: 0.008,
  preRoll: [],          // ring of up to 15 x 30 ms frames = 450 ms pre-roll
  preRollMax: 15,
  activeFrames: null,
  onsetStreak: 0,
  speechFrames: 0,
  silenceFrames: 0,
  speechStartTsMs: 0,
  speechEndTsMs: 0,
  forceNewNext: true,
  maxFrames: 500,       // 15 s max utterance
  minSpeechFrames: 9,   // 270 ms min speech

  // Wake / Armed / Echo-Guard state
  armedUntilMs: 0,
  armedDurationMs: 8000,
  armedTickTimer: null,
  chatInFlight: false,
  turnAudioPending: false,
  echoCooldownUntilMs: 0,
  sttInFlight: 0,
  pendingSegments: [],
  ambientLog: [],
  state: "idle", // idle | speech | stt | armed | speaking

  _vadPreset() {
    const k = $("#chat-vad-sensitivity")?.value || "normal";
    return VAD_PRESETS[k] || VAD_PRESETS.normal;
  },

  _bargeInEnabled() {
    return !!$("#chat-continuous-bargein")?.checked;
  },

  _followUpEnabled() {
    return !!$("#chat-continuous-followup")?.checked;
  },

  _liveTranscriptEnabled() {
    const el = $("#chat-continuous-transcript");
    return el ? !!el.checked : true;
  },

  _showLivePending(phase) {
    if (!this._liveTranscriptEnabled() || activeTab !== "chat") return;
    const wrap = $("#chat-messages");
    if (!wrap) return;
    let el = wrap.querySelector(".msg-row.transcript-live");
    if (!el) {
      wrap.querySelector(".chat-empty")?.remove();
      el = document.createElement("div");
      el.className = "msg-row transcript-live";
      wrap.appendChild(el);
    }
    const timeStr = new Date().toLocaleTimeString("pl-PL", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    el.innerHTML = phase === "stt"
      ? `<span class="tr-time">${esc(timeStr)}</span><span>🧠 Transkrybuję wypowiedź (Polski STT + biometria głosu)…</span>`
      : `<span class="tr-time">${esc(timeStr)}</span><span>🎙️ Wykryto mowę — słucham wypowiedzi…</span>`;
    wrap.scrollTop = wrap.scrollHeight;
  },

  _clearLivePending() {
    $("#chat-messages .msg-row.transcript-live")?.remove();
  },

  isArmed() {
    return this.armedUntilMs > Date.now();
  },

  _resetCapture() {
    this.activeFrames = null;
    this.onsetStreak = 0;
    this.speechFrames = 0;
    this.silenceFrames = 0;
    this.speechStartTsMs = 0;
    this.speechEndTsMs = 0;
  },

  setState(newState, customLabel = null) {
    this.state = newState;
    const hud = $("#continuous-hud");
    const lbl = $("#cont-status-label");
    const btn = $("#btn-chat-continuous");
    const topPill = $("#continuous-topbar-pill");
    if (hud) hud.dataset.state = newState;

    const labels = {
      idle: "🏠 Nasłuch ciągły: czekam na „Alfred…”",
      speech: "🎙️ Wykryto mowę — nagrywam wypowiedź…",
      stt: "🧠 Rozpoznaję mowę (Polski STT)…",
      armed: "🔔 Wybudzony — słucham polecenia…",
      speaking: this._bargeInEnabled()
        ? "🔊 Alfred odpowiada (barge-in aktywny: powiedz „Alfred, stop”)"
        : "🔊 Alfred odpowiada (ochrona przed echem aktywna)",
    };
    if (lbl) lbl.textContent = customLabel || labels[newState] || labels.idle;
    if (btn) {
      btn.classList.toggle("active", this.active && newState !== "armed");
      btn.classList.toggle("armed", this.active && newState === "armed");
      btn.textContent = this.active ? (newState === "armed" ? "🔔 Słucham…" : "🟢 Nasłuch ON") : "🏠 Nasłuch";
    }
    if (topPill) {
      topPill.classList.toggle("hidden", !this.active);
      if (this.active) {
        topPill.textContent = newState === "armed" ? "🔔 Alfred: słucham…" : (newState === "speaking" ? "🔊 Alfred mówi" : "🏠 Nasłuch: ON");
        topPill.className = "pill cont-topbar-pill " + (newState === "armed" ? "pill-warn" : (newState === "speaking" ? "pill-blue" : "pill-ok"));
      }
    }
  },

  armWindow(durationMs = 8000, playChime = false) {
    this.armedDurationMs = durationMs;
    this.armedUntilMs = Date.now() + durationMs;
    if (playChime && this.ackWavB64) {
      audioQueue.unlock();
      audioQueue.enqueueBase64Wav(this.ackWavB64);
      this.echoCooldownUntilMs = Math.max(this.echoCooldownUntilMs, Date.now() + 260);
    }
    this.setState("armed");
    const badge = $("#cont-armed-badge");
    const prog = $("#cont-armed-progress");
    const fill = $("#cont-armed-progress-fill");
    if (badge) badge.classList.remove("hidden");
    if (prog) prog.classList.remove("hidden");
    if (fill) fill.style.width = "100%";

    if (this.armedTickTimer) clearInterval(this.armedTickTimer);
    this.armedTickTimer = setInterval(() => {
      if (!this.active) {
        this.disarmWindow();
        return;
      }
      const left = this.armedUntilMs - Date.now();
      if (left <= 0) {
        // Don't expire mid-sentence while user is actively speaking!
        if (this.activeFrames) {
          this.armedUntilMs = Date.now() + 1500;
          return;
        }
        this.disarmWindow();
        return;
      }
      const sec = Math.ceil(left / 1000);
      if (badge) badge.textContent = `🔔 Słucham polecenia… ${sec} s`;
      if (fill) fill.style.width = `${Math.max(0, Math.min(100, (left / this.armedDurationMs) * 100))}%`;
    }, 100);
  },

  disarmWindow() {
    this.armedUntilMs = 0;
    if (this.armedTickTimer) {
      clearInterval(this.armedTickTimer);
      this.armedTickTimer = null;
    }
    $("#cont-armed-badge")?.classList.add("hidden");
    $("#cont-armed-progress")?.classList.add("hidden");
    if (this.active && !this.chatInFlight && !audioQueue.playing && !this.activeFrames && this.sttInFlight === 0) {
      this.setState("idle");
    }
  },

  addAmbientEntry(entry) {
    this.ambientLog.unshift(entry);
    if (this.ambientLog.length > 25) this.ambientLog.length = 25;
    // Keep raw WAV audio only for the 8 most recent entries to cap browser RAM
    for (let i = 8; i < this.ambientLog.length; i++) {
      if (this.ambientLog[i].wavB64) delete this.ambientLog[i].wavB64;
    }
    const lastEl = $("#cont-ambient-last");
    if (lastEl) lastEl.innerHTML = entry.summaryHtml;
    const det = $("#cont-ambient-details");
    const sum = $("#cont-ambient-summary");
    const list = $("#cont-ambient-list");
    if (det) det.classList.remove("hidden");
    if (sum) sum.textContent = `📜 Dziennik tła (${this.ambientLog.length})`;
    if (list) {
      const enrollOpts = (personsCache.length ? personsCache : [
        { person_id: "przemek", display_name: "Przemek" },
        { person_id: "marta", display_name: "Marta" },
        { person_id: "romek", display_name: "Romek" },
      ]).map((p) => `<option value="${esc(p.person_id)}">${esc(p.display_name)}</option>`).join("");
      list.innerHTML = this.ambientLog.map((it, idx) => {
        const enrollUi = it.wavB64
          ? `<select class="cont-assign-sel" data-cont-enroll-idx="${idx}" title="Zapisz to nagranie jako próbkę biometryczną wybranej osoby"><option value="">🧬 +Próbka…</option>${enrollOpts}</select>`
          : "";
        return `
        <div class="cont-ambient-item">
          <span class="muted-note">${esc(it.time)}</span>
          <span class="pill ${esc(it.pillClass)}">${esc(it.badge)}</span>
          <span>${esc(it.text)}</span>
          <span class="muted-note">(${esc(it.sttMs)} ms)</span>
          ${enrollUi}
        </div>
      `;
      }).join("");
    }
  },

  onChatTurnStart() {
    this.chatInFlight = true;
    this.turnAudioPending = false;
    this.disarmWindow();
    this._resetCapture();
    if (this.active) this.setState("speaking");
  },

  onChatTurnFinished(queuedAudio) {
    this.chatInFlight = false;
    if (queuedAudio && audioQueue.playing) {
      this.turnAudioPending = true;
      return;
    }
    this._afterSpeakingEnded(false);
  },

  _afterSpeakingEnded(wasAborted) {
    this.turnAudioPending = false;
    this.echoCooldownUntilMs = Math.max(this.echoCooldownUntilMs, Date.now() + 420);
    this._resetCapture();
    if (!this.active) return;
    if (!wasAborted && this._followUpEnabled() && !this.chatInFlight) {
      this.armWindow(6000, false);
    } else if (!this.isArmed() && !this.chatInFlight) {
      this.setState("idle");
    }
  },

  async start() {
    if (this.active) return;
    if (micRecorder && micRecorder.state === "recording") {
      micCancelled = true;
      micRecorder.stop();
    }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      showToast("Przeglądarka wymaga HTTPS (https://172.23.0.7:8444) do ciągłego nasłuchu", true);
      return;
    }

    // Home-simulation defaults: unlock Web Audio & turn voice + fillers ON automatically
    audioQueue.unlock();
    if ($("#chat-voice-reply") && !$("#chat-voice-reply").checked) {
      $("#chat-voice-reply").checked = true;
    }
    if ($("#chat-voice-fillers") && !$("#chat-voice-fillers").checked) {
      $("#chat-voice-fillers").checked = true;
    }
    saveChatPrefs();

    // Pre-fetch 120 ms wake-ack chime into RAM (0 ms playback on wake!)
    if (!this.ackWavB64) {
      apiJson("/api/audio/chime?kind=ack").then((r) => {
        if (r && r.wav_b64) this.ackWavB64 = r.wav_b64;
      }).catch(() => {});
    }

    try {
      this.stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
          channelCount: 1,
        },
      });
    } catch (err) {
      showToast(`Brak dostępu do mikrofonu: ${err.message}`, true);
      return;
    }

    const AC = window.AudioContext || window.webkitAudioContext;
    this.audioCtx = new AC();
    if (this.audioCtx.state === "suspended") {
      await this.audioCtx.resume().catch(() => {});
    }
    this.sourceNode = this.audioCtx.createMediaStreamSource(this.stream);
    this.filterNode = this.audioCtx.createBiquadFilter();
    this.filterNode.type = "highpass";
    this.filterNode.frequency.value = 85;
    this.sourceNode.connect(this.filterNode);

    // Reset DSP/VAD buffers
    this.resamplePos = 0;
    this.resampleTail = null;
    this.frameBuf = new Int16Array(this.frameSize);
    this.frameFill = 0;
    this.noiseFloor = 0.008;
    this.preRoll = [];
    this._resetCapture();
    this.pendingSegments = [];
    this.echoCooldownUntilMs = Date.now() + 250;

    // Prefer modern AudioWorklet (off-main-thread capture); clean ScriptProcessor fallback if unsupported
    let attachedWorklet = false;
    if (this.audioCtx.audioWorklet && typeof AudioWorkletNode !== "undefined") {
      try {
        const workletCode = `
          class AlfredCaptureProcessor extends AudioWorkletProcessor {
            process(inputs) {
              const inp = inputs[0];
              if (inp && inp[0] && inp[0].length) {
                this.port.postMessage(inp[0].slice(0));
              }
              return true;
            }
          }
          registerProcessor("alfred-capture-proc", AlfredCaptureProcessor);
        `;
        this.workletUrl = URL.createObjectURL(new Blob([workletCode], { type: "application/javascript" }));
        await this.audioCtx.audioWorklet.addModule(this.workletUrl);
        this.workletNode = new AudioWorkletNode(this.audioCtx, "alfred-capture-proc", { numberOfInputs: 1, numberOfOutputs: 0 });
        this.workletNode.port.onmessage = (ev) => {
          if (this.active && ev.data) this._ingestFloat32(ev.data, this.audioCtx.sampleRate);
        };
        this.filterNode.connect(this.workletNode);
        attachedWorklet = true;
      } catch {
        attachedWorklet = false;
      }
    }
    if (!attachedWorklet) {
      const proc = this.audioCtx.createScriptProcessor(2048, 1, 1);
      proc.onaudioprocess = (ev) => {
        if (!this.active) return;
        const ch0 = ev.inputBuffer.getChannelData(0);
        this._ingestFloat32(ch0, this.audioCtx.sampleRate);
      };
      // Silent sink keeps ScriptProcessor alive without echoing mic to speakers
      const zeroGain = this.audioCtx.createGain();
      zeroGain.gain.value = 0;
      this.filterNode.connect(proc);
      proc.connect(zeroGain);
      zeroGain.connect(this.audioCtx.destination);
      this.processorNode = proc;
    }

    this.active = true;
    this.forceNewNext = true;
    $("#continuous-hud")?.classList.remove("hidden");
    this.setState("idle");
    showToast("🏠 Tryb ciągłego nasłuchu włączony — powiedz „Alfred, …”");
  },

  stop() {
    if (!this.active && !this.stream) return;
    this.active = false;
    this.disarmWindow();
    this._resetCapture();
    this.pendingSegments = [];
    this.preRoll = [];
    try { if (this.workletNode) this.workletNode.disconnect(); } catch {}
    try { if (this.processorNode) this.processorNode.disconnect(); } catch {}
    try { if (this.filterNode) this.filterNode.disconnect(); } catch {}
    try { if (this.sourceNode) this.sourceNode.disconnect(); } catch {}
    if (this.workletUrl) {
      try { URL.revokeObjectURL(this.workletUrl); } catch {}
      this.workletUrl = null;
    }
    if (this.audioCtx) {
      try { this.audioCtx.close(); } catch {}
      this.audioCtx = null;
    }
    if (this.stream) {
      this.stream.getTracks().forEach((tr) => tr.stop());
      this.stream = null;
    }
    this.workletNode = null;
    this.processorNode = null;
    this.filterNode = null;
    this.sourceNode = null;
    $("#continuous-hud")?.classList.add("hidden");
    $("#continuous-topbar-pill")?.classList.add("hidden");
    this._clearLivePending();
    const btn = $("#btn-chat-continuous");
    if (btn) {
      btn.classList.remove("active", "armed");
      btn.textContent = "🏠 Nasłuch";
    }
  },

  _ingestFloat32(samples, inRate) {
    const ratio = inRate / this.targetRate;
    let src = samples;
    if (this.resampleTail !== null) {
      const merged = new Float32Array(samples.length + 1);
      merged[0] = this.resampleTail;
      merged.set(samples, 1);
      src = merged;
    }
    let pos = this.resamplePos;
    while (pos + 1 < src.length) {
      const idx = Math.floor(pos);
      const frac = pos - idx;
      const val = src[idx] + (src[idx + 1] - src[idx]) * frac;
      const clamped = Math.max(-1, Math.min(1, val));
      this.frameBuf[this.frameFill++] = clamped < 0 ? Math.round(clamped * 32768) : Math.round(clamped * 32767);
      if (this.frameFill >= this.frameSize) {
        const frame = new Int16Array(this.frameBuf);
        this.frameFill = 0;
        this._processVadFrame(frame);
      }
      pos += ratio;
    }
    this.resampleTail = src[src.length - 1];
    this.resamplePos = pos - (src.length - 1);
  },

  _processVadFrame(frame) {
    const now = Date.now();
    const isSpeakingOrBusy = audioQueue.playing || this.chatInFlight;
    const inEchoCooldown = now < this.echoCooldownUntilMs;
    const bargeInMode = isSpeakingOrBusy && this._bargeInEnabled();

    // Compute normalized RMS (0..1) and zero-crossing rate (0..1)
    let acc = 0;
    let crossings = 0;
    let prev = frame[0];
    for (let i = 0; i < frame.length; i++) {
      const s = frame[i];
      const nf = s / 32768.0;
      acc += nf * nf;
      if (i > 0 && ((prev >= 0 && s < 0) || (prev < 0 && s >= 0))) crossings++;
      prev = s;
    }
    const rms = Math.sqrt(acc / frame.length);
    const zcr = crossings / (frame.length - 1);

    const preset = this._vadPreset();
    const baseThresh = Math.max(preset.minRms, this.noiseFloor * preset.snrRatio);
    const effThresh = bargeInMode ? baseThresh * 1.65 : baseThresh;

    // Update live VU meter + dynamic threshold marker
    const vuFill = $("#cont-vu-fill");
    const vuTh = $("#cont-vu-thresh");
    if (vuFill) vuFill.style.width = `${Math.min(100, Math.max(2, Math.round(rms * 650)))}%`;
    if (vuTh) vuTh.style.left = `${Math.min(94, Math.max(5, Math.round(effThresh * 650)))}%`;

    // Echo guard: discard mic audio while Alfred speaks (unless barge-in is explicitly enabled) or during echo tail
    if (inEchoCooldown || (isSpeakingOrBusy && !bargeInMode)) {
      if (this.activeFrames) this._resetCapture();
      this.preRoll.length = 0;
      if ((this.chatInFlight || this.turnAudioPending) && this.state !== "speaking") this.setState("speaking");
      return;
    }

    const isSpeech = rms >= effThresh && zcr <= preset.maxZcr;
    if (!isSpeech && !this.activeFrames) {
      this.noiseFloor = 0.96 * this.noiseFloor + 0.04 * rms;
      this.onsetStreak = 0;
      this.preRoll.push(frame);
      if (this.preRoll.length > this.preRollMax) this.preRoll.shift();
      return;
    }

    if (isSpeech) {
      if (!this.activeFrames) {
        this.onsetStreak++;
        this.preRoll.push(frame);
        if (this.preRoll.length > this.preRollMax) this.preRoll.shift();
        if (this.onsetStreak < 2) return; // Require >=60 ms speech onset to ignore single clicks
        this.activeFrames = this.preRoll.slice();
        this.preRoll = [];
        this.speechFrames = this.onsetStreak;
        this.speechStartTsMs = now - (this.onsetStreak * 30);
        this.speechEndTsMs = now;
        this.silenceFrames = 0;
        if (!bargeInMode) {
          this.setState("speech");
          this._showLivePending("speech");
        }
      } else {
        this.activeFrames.push(frame);
        this.speechFrames++;
        this.speechEndTsMs = now;
        this.silenceFrames = 0;
      }
    } else if (this.activeFrames) {
      this.activeFrames.push(frame);
      this.silenceFrames++;
    }

    if (!this.activeFrames) return;

    const postRollFrames = this.isArmed() ? 33 : 25; // 1000 ms armed / 750 ms idle
    const reachedSilence = this.silenceFrames >= postRollFrames;
    const reachedMax = this.activeFrames.length >= this.maxFrames;
    if (!reachedSilence && !reachedMax) return;

    const framesOut = this.activeFrames;
    const spFrames = this.speechFrames;
    const segStartMs = this.speechStartTsMs || (now - framesOut.length * 30);
    const segEndMs = this.speechEndTsMs || now;
    const forceNew = !!this.forceNewNext;
    this.forceNewNext = false;
    this._resetCapture();
    if (spFrames < this.minSpeechFrames) {
      this._clearLivePending();
      if (!isSpeakingOrBusy) this.setState(this.isArmed() ? "armed" : "idle");
      return;
    }

    const wavB64 = encodePcm16MonoWavBase64(framesOut, this.targetRate);
    this._enqueueSegment({
      wavB64,
      armed: this.isArmed(),
      bargeInOnly: bargeInMode,
      startTsMs: segStartMs,
      endTsMs: segEndMs,
      forceNew,
    });
  },

  _enqueueSegment(seg) {
    // Keep queue bounded so slow STT never piles up stale segments
    if (this.pendingSegments.length >= 2) this.pendingSegments.shift();
    this.pendingSegments.push(seg);
    if (this.sttInFlight === 0) this._drainSegments();
  },

  async _drainSegments() {
    while (this.active && this.pendingSegments.length > 0) {
      const seg = this.pendingSegments.shift();
      this.sttInFlight++;
      if (!seg.bargeInOnly && !this.chatInFlight && !audioQueue.playing) {
        this.setState("stt");
        this._showLivePending("stt");
      }
      try {
        const res = await apiJson("/api/audio/listen", {
          method: "POST",
          body: JSON.stringify({
            audio_b64: seg.wavB64,
            speaker: $("#chat-speaker").value,
            zone: $("#chat-zone").value,
            house_mode: $("#chat-house-mode").value,
            private_mode: $("#chat-private").checked,
            remote_audience: $("#chat-remote").checked,
            save_to_memory: $("#chat-save-memory").checked,
            armed: seg.armed || this.isArmed(),
            barge_in_only: seg.bargeInOnly,
            start_ts_ms: seg.startTsMs,
            end_ts_ms: seg.endTsMs,
            force_new_utterance: !!seg.forceNew,
          }),
        });
        if (!this.active) break;
        await this._handleListenResult(res, seg.wavB64);
      } catch (err) {
        if (this.active) {
          showToast(`Błąd nasłuchu STT: ${err.message}`, true);
        }
      } finally {
        this.sttInFlight = Math.max(0, this.sttInFlight - 1);
      }
    }
    if (this.active && !this.chatInFlight && !audioQueue.playing && !this.activeFrames) {
      this.setState(this.isArmed() ? "armed" : "idle");
    }
  },

  async _handleListenResult(res, wavB64 = "") {
    const act = res.action || "ignore";
    const timeStr = new Date().toLocaleTimeString("pl-PL", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    const sttMs = res.stt_ms ?? 0;
    const bio = res.biometrics || null;
    if (bio && bio.confident && bio.detected_speaker && bio.detected_speaker !== "unknown") {
      lastBiometricSpeaker = bio.detected_speaker;
      if ($("#chat-speaker")?.value === "auto") updateChatContextSummary();
    }
    const spLabel = res.speaker_name || res.speaker || "unknown";
    const bioPct = bio && bio.available ? Math.round(Number(bio.score || 0) * 100) : null;
    const isCl = !!(bio && bio.is_unknown_cluster) || isUnknownClusterId(res.speaker);
    const whoPrefix = res.speaker_mode === "auto"
      ? (bio && bio.confident
        ? `🧬 ${spLabel} (${bioPct}%)`
        : (isCl ? `🔍 ${spLabel}${bioPct !== null ? ` (${bioPct}%)` : ""}` : `❓ ${spLabel}${bioPct !== null ? ` (${bioPct}%)` : ""}`))
      : (bio && bio.confident
        ? `${spLabel} [🧬 ${bio.detected_name} ${bioPct}%]`
        : (bio && bio.is_unknown_cluster ? `${spLabel} [🔍 ${bio.detected_name}${bioPct !== null ? ` ${bioPct}%` : ""}]` : spLabel));

    const emitChatTranscript = (badge, pillClass, extraText = "") => {
      if (!this._liveTranscriptEnabled()) return;
      appendTranscriptLine(
        {
          ts: Date.now(),
          time: timeStr,
          speaker: res.speaker || "unknown",
          speaker_name: spLabel,
          speaker_mode: res.speaker_mode || "auto",
          bio_score: bio && bio.available ? Number(bio.cluster_score ?? bio.score ?? 0) : null,
          bio_confident: !!(bio && bio.confident),
          bio_is_cluster: isCl,
          bio_detected_name: bio && bio.detected_name ? bio.detected_name : null,
          cluster_new: !!(bio && bio.cluster_new),
          cluster_samples: bio && bio.cluster_samples != null ? Number(bio.cluster_samples) : null,
          text: extraText || res.text || "",
          text_fast: res.text_fast || res.text || "",
          utterance_id: res.utterance_id || null,
          merged: !!res.merged,
          chunks_count: res.chunks_count != null ? Number(res.chunks_count) : 1,
          action: act,
          badge,
          pill_class: pillClass,
          zone: res.zone || $("#chat-zone")?.value || "",
          stt_ms: sttMs,
          inbox_clip_id: res.inbox_clip_id || null,
          l1_utterance_id: res.memory_save?.utterance_id ?? null,
          refine_job_id: res.refine_job_id || null,
          refine_pending: !!res.refine_pending,
          refine_model: res.refine_model || null,
        },
        { persist: true }
      );
    };

    if (act === "ignore") {
      this._clearLivePending();
      return;
    }

    if (act === "stop_speaking") {
      if (currentChatAbort) { try { currentChatAbort.abort(); } catch {} }
      audioQueue.stop();
      this.disarmWindow();
      emitChatTranscript("⏹️ Stop", "pill-warn", res.text || "stop");
      this.addAmbientEntry({
        time: timeStr,
        badge: "⏹️ Stop",
        pillClass: "pill-warn",
        text: `${whoPrefix}: ${res.text || "stop"}`,
        sttMs,
        summaryHtml: `⏹️ Przerwano głosem (<strong>${esc(whoPrefix)}</strong>): <strong>„${esc(res.text)}”</strong> (${esc(sttMs)} ms)`,
      });
      showToast("⏹️ Przerwano mowę Alfreda");
      return;
    }

    if (act === "wake_denied") {
      this.disarmWindow();
      emitChatTranscript("🚫 Wake blok", "pill-err");
      this.addAmbientEntry({
        time: timeStr,
        badge: "🚫 Wake blok",
        pillClass: "pill-err",
        text: `${whoPrefix}: ${res.text}`,
        sttMs,
        wavB64,
        rawText: res.text || "",
        summaryHtml: `🚫 <strong>${esc(res.deny_reason || "Resident-Only Wake")}</strong> • „${esc(res.text)}”`,
      });
      return;
    }

    if (act === "wake_armed") {
      if (res.ack_wav_b64) this.ackWavB64 = res.ack_wav_b64;
      if (currentChatAbort) { try { currentChatAbort.abort(); } catch {} }
      audioQueue.stop();
      emitChatTranscript("🔔 Wybudzenie", "pill-warn");
      this.addAmbientEntry({
        time: timeStr,
        badge: "🔔 Wake",
        pillClass: "pill-warn",
        text: `${whoPrefix}: ${res.text}`,
        sttMs,
        summaryHtml: `🔔 Wybudzono (<strong>${esc(whoPrefix)}</strong>): <strong>„${esc(res.text)}”</strong> — powiedz polecenie w ciągu 8 s…`,
      });
      this.armWindow(8000, true);
      return;
    }

    if (act === "command") {
      this._clearLivePending();
      if (res.ack_wav_b64) this.ackWavB64 = res.ack_wav_b64;
      this.disarmWindow();
      if (currentChatAbort) { try { currentChatAbort.abort(); } catch {} }
      audioQueue.stop();
      const cmd = (res.command || "").trim();
      if (!cmd) return;
      // Play gentle 120 ms rising wake-ack chime right before filler/answer (exact home UX!)
      if (res.triggered_by === "wake_word" && res.ack_wav_b64 && $("#chat-voice-reply")?.checked) {
        audioQueue.unlock();
        audioQueue.enqueueBase64Wav(res.ack_wav_b64);
      }
      const wakeTag = res.triggered_by === "wake_word" ? "🔔 wake: Alfred" : "🔁 dopowiedzenie";
      this.addAmbientEntry({
        time: timeStr,
        badge: res.triggered_by === "wake_word" ? "🔔 Polecenie" : "🔁 Kontynuacja",
        pillClass: "pill-ok",
        text: `${whoPrefix}: ${res.text}`,
        sttMs,
        wavB64,
        rawText: res.text || "",
        summaryHtml: `🔔 Polecenie od <strong>${esc(whoPrefix)}</strong> (${esc(sttMs)} ms): <strong>„${esc(cmd)}”</strong>`,
      });
      await sendChatMessage(cmd, {
        keepQueue: true,
        wakeTag,
        resolvedSpeaker: res.speaker,
        biometrics: bio,
        refineJobId: res.refine_job_id || null,
        inboxClipId: res.inbox_clip_id || null,
      });
      return;
    }

    if (act === "ambient_recorded") {
      emitChatTranscript("💾 Tło → L1", "pill-blue");
      this.addAmbientEntry({
        time: timeStr,
        badge: "💾 Tło → L1",
        pillClass: "pill-blue",
        text: `${whoPrefix}: ${res.text}`,
        sttMs,
        wavB64,
        rawText: res.text || "",
        summaryHtml: `💾 <strong>Tło zapisane w L1</strong> [<strong>${esc(whoPrefix)}</strong>, ${esc(sttMs)} ms]: „${esc(res.text)}”`,
      });
      return;
    }

    if (act === "ambient_private_dropped") {
      emitChatTranscript("🔕 Prywatne", "pill-warn");
      this.addAmbientEntry({
        time: timeStr,
        badge: "🔕 Prywatne",
        pillClass: "pill-warn",
        text: `${whoPrefix}: ${res.text}`,
        sttMs,
        wavB64,
        rawText: res.text || "",
        summaryHtml: `🔕 <strong>Tryb prywatny / zdalny</strong> [${esc(whoPrefix)}] — wypowiedź odrzucona (0 zapisu): „${esc(res.text)}”`,
      });
      return;
    }

    // ambient_ignored (save_to_memory OFF, no wake word)
    emitChatTranscript("👂 Tło", "pill-muted");
    this.addAmbientEntry({
      time: timeStr,
      badge: "👂 Tło",
      pillClass: "pill-muted",
      text: `${whoPrefix}: ${res.text}`,
      sttMs,
      wavB64,
      rawText: res.text || "",
      summaryHtml: `👂 <strong>Tło</strong> [<strong>${esc(whoPrefix)}</strong>, brak „Alfred”, ${esc(sttMs)} ms]: „${esc(res.text)}”`,
    });
  },
};

audioQueue.onStart = () => {
  if (homeListener.active && (homeListener.chatInFlight || homeListener.turnAudioPending)) {
    homeListener.setState("speaking");
  }
};
audioQueue.onIdle = (wasAborted) => {
  if (homeListener.active) {
    if (homeListener.turnAudioPending) {
      homeListener._afterSpeakingEnded(wasAborted);
    } else {
      // Short ack chime finished -> tiny echo tail then stay armed/idle
      homeListener.echoCooldownUntilMs = Math.max(homeListener.echoCooldownUntilMs, Date.now() + 180);
    }
  }
};

// ---------------------------------------------------------------------------
// TAB 2: OVERVIEW & SYSTEM STATUS
// ---------------------------------------------------------------------------

async function loadOverview() {
  const ov = await apiJson("/api/overview");
  updateLiveStatusPill(ov);

  // LLM cards
  const llmMeta = [
    ["bocian", "Bocian S 1.01 (24/7 real-time)", "Node 1 • :8443"],
    ["gemma", "Gemma-4-12B (24/7 tło + OCR)", "Node 0 • :8445"],
    ["qwen-flash", "Qwen3.8-Flash-Next (ndz 03:30)", "Profil night • :8447"],
  ];
  $("#llm-cards").innerHTML = llmMeta.map(([k, title, sub]) => {
    const info = ov.llms?.[k] || {};
    const ok = !!info.ok;
    const badge = ok
      ? (info.busy
        ? `<span class="pill pill-blue">⚙️ PRACUJE (${info.latency_ms} ms)</span>`
        : `<span class="pill pill-ok">ONLINE (${info.latency_ms} ms)</span>`)
      : (info.loading
        ? `<span class="pill pill-warn">⏳ ŁADOWANIE MODELU</span>`
        : (k === "qwen-flash" ? `<span class="pill pill-muted">UŚPIONY (niedziela 03:30)</span>` : `<span class="pill pill-err">OFFLINE</span>`));
    const slots = ok ? `Sloty wolne: ${info.slots_idle ?? "?"}, zajęte: ${info.slots_processing ?? 0}` : (info.error || "Zatrzymany");
    return `<div class="kpi-card">
      <div class="card-header"><div class="kpi-title">${esc(title)}</div>${badge}</div>
      <div class="kpi-sub">${esc(sub)}</div>
      <div class="kpi-sub mt-4">${esc(slots)}</div>
    </div>`;
  }).join("");

  // Gemini Router
  const gr = ov.gemini_router || {};
  const cds = ov.redis?.gemini_cooldowns || {};
  const cdText = Object.keys(cds).length
    ? Object.entries(cds).map(([m, v]) => `${m}: ${v.ttl_s}s (${v.reason})`).join("; ")
    : "Brak aktywnych cooldownów";
  $("#gemini-router-box").innerHTML = [
    ["GEMINI_API_KEY", gr.api_key_set ? '<span class="pill pill-ok">Ustawiony</span>' : '<span class="pill pill-warn">Brak</span>'],
    ["voice_fast", esc((gr.voice_models || []).join(" → "))],
    ["research / mediator", esc((gr.research_models || []).join(" → "))],
    ["deep_async", esc((gr.deep_models || []).join(" → "))],
    ["thinkingLevel / Search", `${esc(gr.thinking_level)} / ${gr.search_enabled ? "ON" : "OFF"}`],
    ["Circuit breaker", esc(cdText)],
  ].map(([k, v]) => `<div class="kv-row"><span class="kv-key">${k}</span><span class="kv-val">${v}</span></div>`).join("");

  // Privacy zones toggle + Redis streams
  const pzones = new Set(ov.redis?.private_zones || []);
  const allZones = ["biuro", "salon", "kuchnia", "sypialnia"];
  $("#privacy-zones-box").innerHTML = `<div class="btn-row">` + allZones.map((z) => {
    const active = pzones.has(z);
    return `<button class="btn btn-sm ${active ? "btn-danger" : "btn-secondary"}" data-toggle-zone="${z}" data-next="${!active}">
      ${active ? "🔕" : "🎙️"} ${z}: ${active ? "TRYB PRYWATNY" : "nasłuch aktywny"}
    </button>`;
  }).join("") + `</div>`;

  const streams = ov.redis?.streams || {};
  $("#redis-streams-box").innerHTML = [
    ["Bufor RAM redis-l1", `${esc(ov.redis?.l1_ram_memory_human)} (${ov.redis?.l1_ram_keys ?? 0} kluczy)`],
    ["stream:l1_transcripts", `${streams["stream:l1_transcripts"] ?? 0} zdarzeń`],
    ["stream:wake_commands", `${streams["stream:wake_commands"] ?? 0} zdarzeń`],
  ].map(([k, v]) => `<div class="kv-row"><span class="kv-key">${k}</span><span class="kv-val">${v}</span></div>`).join("");

  // Containers table
  if (ov.household && window.AlfredHousehold) window.AlfredHousehold.set(ov.household);
  const containers = ov.containers || [];
  const up = containers.filter((c) => c.state === "running").length;
  if ($("#container-count")) $("#container-count").textContent = `${up}/${containers.length} działa`;
  $("#containers-tbody").innerHTML = containers.map((c) => {
    const stClass = c.state === "running"
      ? (c.health === "unhealthy" ? "pill-err" : "pill-ok")
      : "pill-muted";
    const btns = [];
    if (c.loggable) btns.push(`<button class="btn btn-secondary btn-sm" data-view-log="${esc(c.service)}">Logi</button>`);
    if (c.restartable) btns.push(`<button class="btn btn-secondary btn-sm" data-restart-svc="${esc(c.service)}">Restart</button>`);
    return `<tr>
      <td><strong>${esc(c.service)}</strong></td>
      <td><code>${esc(c.name)}</code></td>
      <td class="muted-note">${esc(c.image)}</td>
      <td><span class="pill ${stClass}">${esc(c.status || c.state)}</span></td>
      <td><div class="btn-row">${btns.join("")}</div></td>
    </tr>`;
  }).join("");
}

// ---------------------------------------------------------------------------
// TAB 3: MEMORY STATS, DATE-RANGE PURGE & BROWSER
// ---------------------------------------------------------------------------

function toLocalDatetimeInput(d) {
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function setPresetRange(mins) {
  const end = new Date();
  const start = new Date(end.getTime() - mins * 60 * 1000);
  $("#purge-start").value = toLocalDatetimeInput(start);
  $("#purge-end").value = toLocalDatetimeInput(end);
  $("#btn-purge-exec").disabled = true;
  $("#purge-result").innerHTML = "";
}

function buildMemoryKpiCardsHtml(st) {
  const metaList = (items) =>
    `<div class="kpi-meta-list">${items.filter(Boolean).map((x) => `<span class="kpi-meta-item">${x}</span>`).join("")}</div>`;
  const l3Title = st.debug_mode
    ? "L3 — Fakty wspólne & Sejfy"
    : "L3 — Fakty wspólne (HOUSEHOLD)";
  const l3Val = st.debug_mode ? (st.l3.total ?? st.l3.total_household ?? st.l3.total_public) : (st.l3.total_household ?? st.l3.total_public);
  const cards = [
    [
      "l1",
      "L1 — Surowe transkrypcje",
      esc(st.l1.total),
      metaList([
        `24 h: <strong>${esc(st.l1.last_24h)}</strong>`,
        `Pass 2 refined: <strong>${esc(st.l1.refined)}</strong>`,
        `RAM: <strong>${esc(st.redis?.l1_ram_memory_human || "?")}</strong>`,
      ]),
    ],
    [
      "l2",
      "L2 — Wątki rozmów",
      esc(st.l2.total),
      metaList([
        `pgvector 1024-dim: <strong>${esc(st.l2.with_embeddings ?? 0)}</strong>`,
        st.debug_mode && (st.l2.vault_total ?? 0) > 0 ? `🔐 Sejfy: <strong>${esc(st.l2.vault_total)}</strong>` : "",
        `Ost.: ${esc(fmtTime(st.l2.latest))}`,
      ]),
    ],
    [
      "l3",
      l3Title,
      esc(l3Val),
      metaList([
        `Potwierdzone: <strong>${esc(st.l3.confirmed)}</strong>`,
        `pgvector: <strong>${esc(st.l3.with_embeddings)}</strong>`,
        st.debug_mode ? `🏠 Wspólne: <strong>${esc(st.l3.total_household ?? st.l3.total_public)}</strong>` : "",
        st.debug_mode ? `🔐 Sejfy: <strong>${(() => {
          const vmap = st.l3.vaults_by_owner || {};
          const adults = window.AlfredHousehold?.adults?.() || [];
          if (adults.length) {
            return adults.map((m) => {
              const cnt = vmap[m.id] ?? st.l3[`vault_${m.id}`] ?? 0;
              return `${esc(m.display_name.charAt(0).toUpperCase())}:${esc(cnt)}`;
            }).join(" / ");
          }
          return `P:${esc(st.l3.vault_przemek ?? 0)} / M:${esc(st.l3.vault_marta ?? 0)}`;
        })()}</strong>` : "",
      ]),
    ],
    [
      "messages",
      "Graf Wiedzy & Archiwum",
      `${esc(st.kg.entities)} <span class="kpi-unit">enc.</span> / ${esc(st.kg.relations)} <span class="kpi-unit">rel.</span>`,
      metaList([
        `Czaty: <strong>${esc(st.messages.total_public)}</strong>`,
        `Streszczenia: <strong>${esc(st.messages.digests_total)}</strong>`,
        `Router: <strong>${esc(st.router_training.examples)}</strong>`,
      ]),
    ],
  ];
  return cards.map(([layer, t, vHtml, subHtml]) =>
    `<div class="kpi-card ${st.debug_mode ? "kpi-clickable" : ""}" ${st.debug_mode ? `data-jump-browse="${layer}" title="Kliknij, aby przeglądać warstwę ${layer.toUpperCase()}"` : ""}>
      <div class="kpi-title">${esc(t)}</div>
      <div class="kpi-value">${vHtml}</div>
      <div class="kpi-sub">${subHtml}</div>
    </div>`
  ).join("");
}

async function loadMemory({ subtab = null } = {}) {
  const effSub = subtab || activeSubtabs.memory || "inbox";
  const st = await apiJson("/api/memory/stats");
  setDebugModeUI(st.debug_mode);
  $("#memory-kpi-cards").innerHTML = buildMemoryKpiCardsHtml(st);

  const l1z = (st.l1.by_zone || []).map((x) => `<span class="pill pill-blue">${esc(x.zone)}: ${x.count}</span>`).join(" ") || '<span class="muted-note">brak</span>';
  const l3c = (st.l3.by_category || []).map((x) => `<span class="pill pill-ok">${esc(x.category)}: ${x.count}</span>`).join(" ") || '<span class="muted-note">brak</span>';
  const msgs = (st.messages.by_platform_kind || []).map((x) => `<span class="pill pill-purple">${esc(x.platform)}/${esc(x.kind)}: ${x.count}</span>`).join(" ") || '<span class="muted-note">brak</span>';
  const l3Lbl = st.debug_mode ? "L3 (wspólne + sejfy) wg kategorii:" : "L3 wspólne (HOUSEHOLD) wg kategorii:";
  $("#memory-breakdown-box").innerHTML = `
    <div class="kv-list">
      <div><div class="kv-key">L1 wg stref:</div><div class="mt-4">${l1z}</div></div>
      <div class="mt-8"><div class="kv-key">${l3Lbl}</div><div class="mt-4">${l3c}</div></div>
      <div class="mt-8"><div class="kv-key">Archiwum wiadomości (WA/Messenger/Signal):</div><div class="mt-4">${msgs}</div></div>
      <div class="mt-8 kv-row"><span class="kv-key">Najstarszy wpis L1</span><span class="kv-val">${fmtTime(st.l1.earliest)}</span></div>
      <div class="kv-row"><span class="kv-key">Kolejka douczania routera (Gemma)</span><span class="kv-val">${st.router_training.pending_queue} oczekujących</span></div>
    </div>
  `;

  if (!$("#purge-start").value) setPresetRange(60);
  if (effSub === "dreaming") {
    await loadDreamingStatus();
  }
  if (effSub === "browser" && st.debug_mode) {
    await loadMemoryBrowse();
  }
}

let dreamingModelsMeta = [];
let dreamingSelectedPreset = "7d";

function _fmtIsoDateLocal(d) {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

function getDreamingRangeLabel() {
  if (dreamingSelectedPreset === "all") return "Wszystko (cała historia)";
  const presetLabels = {
    "7d": "Ostatnie 7 dni",
    "30d": "Ostatnie 30 dni",
    "90d": "Ostatnie 90 dni",
    "180d": "Ostatnie 6 miesięcy (180 dni)",
    "365d": "Ostatnie 12 miesięcy (365 dni)",
  };
  if (dreamingSelectedPreset && presetLabels[dreamingSelectedPreset]) {
    return presetLabels[dreamingSelectedPreset];
  }
  const df = ($("#dream-date-from")?.value || "").trim();
  const dtVal = ($("#dream-date-to")?.value || "").trim();
  if (df && dtVal) return `${df} → ${dtVal}`;
  if (df) return `Od ${df}`;
  if (dtVal) return `Do ${dtVal}`;
  return "Wszystko (cała historia)";
}

function updateDreamingControlHints() {
  const engine = ($("#dream-model-select")?.value || "gemma").trim();
  const rangeLbl = getDreamingRangeLabel();
  const meta = (dreamingModelsMeta || []).find((m) => m.id === engine);
  const fallbackMeta = {
    gemma: { short_label: "Gemma-4-12B", note: "100% lokalnie (HOUSEHOLD + sejfy PRIVATE:*), bez pauzy Bociana." },
    bocian: { short_label: "Bocian S 1.01", note: "100% lokalnie na węźle 1 (HOUSEHOLD + sejfy PRIVATE:*); dzieli slot z głosem/HA." },
    "qwen-flash": { short_label: "Qwen3.8-Flash", note: "Najgłębsza analiza 100% lokalnie; pauzuje Bociana na ~6–10 min i automatycznie go przywraca." },
    gemini: { short_label: "Gemini API", note: "Szybka chmura dla L2 HOUSEHOLD (z maskowaniem PII); surowe L1/czaty i sejfy PRIVATE:* zawsze pozostają lokalnie na Gemmie." },
  }[engine] || { short_label: engine, note: "" };
  const shortLbl = meta?.short_label || fallbackMeta.short_label;
  const noteEl = $("#dream-model-note");
  if (noteEl) noteEl.textContent = meta?.note || fallbackMeta.note;

  const sumEl = $("#dream-range-summary");
  if (sumEl) sumEl.textContent = rangeLbl;

  $$(".dream-card-model-badge").forEach((el) => {
    const stg = el.dataset.stage || "";
    if (stg === "l1_to_l2" && engine === "gemini") {
      el.textContent = "Gemma-4-12B (ochrona L1)";
      el.className = "pill pill-blue dream-card-model-badge";
    } else if (engine === "gemini") {
      el.textContent = `${shortLbl} (+Gemma sejfy)`;
      el.className = "pill pill-ok dream-card-model-badge";
    } else if (engine === "qwen-flash") {
      el.textContent = shortLbl;
      el.className = "pill pill-purple dream-card-model-badge";
    } else if (engine === "bocian") {
      el.textContent = shortLbl;
      el.className = "pill pill-warn dream-card-model-badge";
    } else {
      el.textContent = shortLbl;
      el.className = "pill pill-blue dream-card-model-badge";
    }
  });
  $$(".dream-card-range-hint").forEach((el) => {
    el.innerHTML = `Zakres: <strong>${esc(rangeLbl)}</strong>`;
  });
}

function applyDreamingRangePreset(preset, days) {
  dreamingSelectedPreset = preset;
  const fromEl = $("#dream-date-from");
  const toEl = $("#dream-date-to");
  if (preset === "all" || Number(days) <= 0) {
    if (fromEl) fromEl.value = "";
    if (toEl) toEl.value = "";
  } else {
    const today = new Date();
    const start = new Date(today.getFullYear(), today.getMonth(), today.getDate() - Math.max(0, Number(days) - 1));
    if (fromEl) fromEl.value = _fmtIsoDateLocal(start);
    if (toEl) toEl.value = _fmtIsoDateLocal(today);
  }
  $$(".dream-preset-btn").forEach((b) => {
    b.classList.toggle("is-active", b.dataset.preset === preset);
  });
  updateDreamingControlHints();
}

function buildDreamingCommonPayload() {
  const engine = ($("#dream-model-select")?.value || "gemma").trim();
  const df = ($("#dream-date-from")?.value || "").trim();
  const dtVal = ($("#dream-date-to")?.value || "").trim();
  if (dreamingSelectedPreset === "all") {
    return { engine, all_time: true, lookback_days: 0, range_preset: "all" };
  }
  const presetDaysMap = { "7d": 7, "30d": 30, "90d": 90, "180d": 180, "365d": 365 };
  if (dreamingSelectedPreset && presetDaysMap[dreamingSelectedPreset]) {
    return {
      engine,
      all_time: false,
      lookback_days: presetDaysMap[dreamingSelectedPreset],
      range_preset: dreamingSelectedPreset,
    };
  }
  if (!df && !dtVal) {
    return { engine, all_time: true, lookback_days: 0, range_preset: "all" };
  }
  return {
    engine,
    all_time: false,
    date_from: df || null,
    date_to: dtVal || null,
    range_preset: "custom",
  };
}

function syncDreamingModelsSelect(models) {
  if (!Array.isArray(models) || !models.length) return;
  dreamingModelsMeta = models;
  const sel = $("#dream-model-select");
  if (!sel) return;
  const cur = sel.value || "gemma";
  const icons = { gemma: "🏠", bocian: "⚡", "qwen-flash": "🧠", gemini: "✨" };
  sel.innerHTML = models
    .map((m) => {
      const icon = icons[m.id] || "🤖";
      const dis = m.available ? "" : " disabled";
      const suffix = m.available ? "" : " [niedostępny]";
      return `<option value="${esc(m.id)}"${dis}>${icon} ${esc(m.label || m.id)}${suffix}</option>`;
    })
    .join("");
  const curObj = models.find((m) => m.id === cur && m.available);
  sel.value = curObj ? cur : "gemma";
  updateDreamingControlHints();
}

function renderDreamingStatus(data) {
  const job = data.job || {};
  const q = data.queues || {};
  const running = !!job.running;
  if (Array.isArray(data.models) && data.models.length) {
    syncDreamingModelsSelect(data.models);
  }
  const mLbl = job.model_label || job.engine || "gemma";
  const rLbl = job.range_label ? ` • ${job.range_label}` : "";

  const pill = $("#dreaming-state-pill");
  if (pill) {
    if (running) {
      pill.textContent = job.cancel_requested
        ? `⏹️ Zatrzymywanie: ${job.action}…`
        : `⏳ Działa: ${job.action} (${mLbl}${rLbl}) • ${job.elapsed_s ?? 0} s`;
      pill.className = "pill pill-warn";
    } else if (job.status === "cancelled") {
      pill.textContent = `⏹️ Zatrzymano: ${job.action} (${mLbl}${rLbl}, ${job.elapsed_s ?? 0} s)`;
      pill.className = "pill pill-warn";
    } else if (job.status === "done") {
      pill.textContent = `✅ Ostatnie: ${job.action} (${mLbl}${rLbl}, ${job.elapsed_s ?? 0} s)`;
      pill.className = "pill pill-ok";
    } else if (job.status === "error") {
      pill.textContent = `❌ Błąd: ${job.action}`;
      pill.className = "pill pill-err";
    } else {
      pill.textContent = "Bezczynny";
      pill.className = "pill pill-muted";
    }
  }
  const dreamCancelBtn = $("#btn-dreaming-cancel");
  if (dreamCancelBtn) {
    dreamCancelBtn.classList.toggle("hidden", !running);
    dreamCancelBtn.disabled = !!job.cancel_requested;
    dreamCancelBtn.textContent = job.cancel_requested ? "⏹️ Zatrzymywanie…" : "⏹️ Przerwij";
  }

  ["#btn-dream-l1-l2", "#btn-dream-l2-l3", "#btn-dream-weekly", "#btn-dream-full"].forEach((sel) => {
    const b = $(sel);
    if (b) b.disabled = running;
  });

  const qBar = $("#dreaming-queues-bar");
  if (qBar) {
    qBar.innerHTML = [
      `<span class="pill ${(q.l1_uncompressed_voice || 0) > 0 ? "pill-warn" : "pill-ok"}">L1 głos/czat czeka: ${q.l1_uncompressed_voice ?? 0} (powiązane: ${q.l1_linked_to_l2 ?? 0})</span>`,
      `<span class="pill ${(q.l1_uncompressed_chats || 0) > 0 ? "pill-purple" : "pill-ok"}">Czaty do L2: ${q.l1_uncompressed_chats ?? 0}</span>`,
      `<span class="pill ${(q.l2_needs_recompress || 0) > 0 ? "pill-warn" : "pill-muted"}">Pass 2 (Canary) do przeliczenia: ${q.l2_needs_recompress ?? 0}</span>`,
      `<span class="pill ${(q.l2_pending_l3 || 0) > 0 ? "pill-warn" : "pill-ok"}">L2 czeka na L3: ${q.l2_pending_l3 ?? 0}</span>`,
      `<span class="pill pill-blue">Weekly 90d czeka: ${q.l2_pending_weekly_90d ?? 0} / ${q.l2_total_90d ?? 0}</span>`,
      `<span class="pill pill-ok">Powiązania L2 ↔ L3: ${q.l3_linked_sources ?? 0}</span>`,
    ].join(" ");
  }

  const box = $("#dreaming-job-status");
  if (box) {
    if (running) {
      box.innerHTML = `<div class="alert alert-info">⏳ <strong>${esc(job.phase || "Przetwarzanie…")}</strong> (czas: ${esc(job.elapsed_s ?? 0)} s • model: <code>${esc(mLbl)}</code>${job.range_label ? ` • zakres: <strong>${esc(job.range_label)}</strong>` : ""})</div>`;
    } else if (job.status === "done" && job.result) {
      box.innerHTML = `<div class="alert alert-ok">
        ✅ Zakończono <strong>${esc(job.action)}</strong> (<code>${esc(mLbl)}</code>${job.range_label ? ` • ${esc(job.range_label)}` : ""}, ${esc(job.elapsed_s ?? 0)} s):
        <pre class="log-pre mt-8" style="max-height:160px">${esc(JSON.stringify(job.result, null, 2))}</pre>
      </div>`;
    } else if (job.status === "cancelled") {
      box.innerHTML = `<div class="alert alert-warn">⏹️ Zatrzymano <strong>${esc(job.action)}</strong> (${esc(mLbl)}${rLbl}, ${esc(job.elapsed_s ?? 0)} s): ${esc(job.phase || "")}</div>`;
    } else if (job.status === "error") {
      box.innerHTML = `<div class="alert alert-err">❌ Błąd zadania <strong>${esc(job.action)}</strong> (${esc(mLbl)}${rLbl}): ${esc(job.error || job.phase)}</div>`;
    } else {
      box.innerHTML = "";
    }
  }
}

async function loadDreamingStatus() {
  if (dreamingPollInFlight) return;
  dreamingPollInFlight = true;
  try {
    const data = await apiJson("/api/dreaming/status");
    const wasRunning = !!dreamingPollTimer;
    renderDreamingStatus(data);
    if (data.job?.running) {
      if (!dreamingPollTimer) {
        dreamingPollTimer = setInterval(() => {
          if (!document.hidden && !dreamingPollInFlight) loadDreamingStatus();
        }, 3000);
      }
    } else if (wasRunning) {
      clearInterval(dreamingPollTimer);
      dreamingPollTimer = null;
      if (data.job?.status === "done") {
        showToast(`Dreaming (${data.job.action}) zakończony`);
      } else if (data.job?.status === "error") {
        showToast(`Błąd dreaming: ${data.job.error}`, true);
      }
      if (activeTab === "memory") {
        const st = await apiJson("/api/memory/stats");
        renderMemoryStatsOnly(st);
        if (st.debug_mode) await loadMemoryBrowse();
      }
    }
  } catch (err) {
    if (dreamingPollTimer) { clearInterval(dreamingPollTimer); dreamingPollTimer = null; }
  } finally {
    dreamingPollInFlight = false;
  }
}

function renderMemoryStatsOnly(st) {
  setDebugModeUI(st.debug_mode);
  $("#memory-kpi-cards").innerHTML = buildMemoryKpiCardsHtml(st);
  renderChatAppsStatCards("#memory-chat-apps-cards", st.chat_apps || {}, {}, true);
}

async function triggerManualDreaming(endpoint, payload, confirmMsg = "") {
  if (confirmMsg && !confirm(confirmMsg)) return;
  const data = await apiJson(endpoint, {
    method: "POST",
    body: JSON.stringify(payload),
  });
  renderDreamingStatus(data);
  if (data.job?.running && !dreamingPollTimer) {
    dreamingPollTimer = setInterval(() => {
      if (!document.hidden && !dreamingPollInFlight) loadDreamingStatus();
    }, 3000);
  }
  showToast(`Uruchomiono dreaming: ${data.job?.action || endpoint}`);
}

function renderChatAppsStatCards(containerSel, chatApps, bridgeHealth, withDeleteBtns) {
  const el = $(containerSel);
  if (!el) return;
  const meta = [
    ["whatsapp", "💚 WhatsApp (Read-Only)", "mautrix-whatsapp"],
    ["messenger", "💙 Facebook Messenger (Read-Only)", "mautrix-meta"],
    ["signal", "💬 Signal 1:1 (Czat z Alfredem)", "signal-api"],
  ];
  el.innerHTML = meta.map(([key, title, hKey]) => {
    const s = chatApps[key] || {};
    const h = bridgeHealth[hKey];
    const badge = h
      ? `<span class="pill ${h.status === "ok" ? "pill-ok" : "pill-err"}">${h.status === "ok" ? "ONLINE" : "OFFLINE"}</span>`
      : `<span class="pill pill-blue">${esc(s.unique_chats ?? 0)} czatów</span>`;
    const topChips = (s.top_chats || []).slice(0, 5).map((c) =>
      withDeleteBtns
        ? `<button type="button" class="chip" data-pick-del-chat="${esc(key)}" data-chat-name="${esc(c.chat_name)}" title="Kliknij, aby wybrać do usunięcia">${esc(c.chat_name)} (${c.count})</button>`
        : `<span class="pill pill-muted">${esc(c.chat_name)}: ${c.count}</span>`
    ).join(" ");
    const delBtn = withDeleteBtns
      ? `<div class="kpi-footer"><div class="btn-row"><button type="button" class="btn btn-danger btn-sm" data-quick-del-platform="${esc(key)}">🗑️ Wyczyść ${esc(key)}</button></div></div>`
      : "";
    const scopeSplit = debugModeEnabled && ((s.vault_count ?? 0) > 0 || (s.household_count ?? 0) > 0)
      ? `<div class="kpi-sub mt-4">🏠 Wspólne: <strong>${s.household_count ?? 0}</strong> • 🔐 Sejfy: <strong>${s.vault_count ?? 0}</strong></div>`
      : "";
    return `<div class="kpi-card">
      <div class="card-header"><div class="kpi-title">${title}</div>${badge}</div>
      <div class="kpi-value">${esc(s.messages_total ?? 0)} <span style="font-size:13px;font-weight:500;color:var(--text-muted)">wiad.</span></div>
      ${scopeSplit}
      <div class="kpi-sub">Tekst: ${s.text_count ?? 0} • 🎙️ Głosówki F25: ${s.voice_count ?? 0} • 🖼️ Zdjęcia: ${s.image_count ?? 0}</div>
      <div class="kpi-sub mt-4">Czaty: ${s.unique_chats ?? 0} • Streszczenia Gemmy: ${s.digests_total ?? 0} (pilne dziś: ${s.digests_action_today ?? 0})</div>
      <div class="kpi-sub mt-4">Kompresja L2/L3: <strong>${s.compressed_count ?? 0}</strong> gotowe • <strong>${s.uncompressed_count ?? 0}</strong> oczekuje</div>
      <div class="kpi-sub mt-4">Ostatnia: ${fmtTime(s.latest)}</div>
      ${topChips ? `<div class="quick-prompts mt-8">${topChips}</div>` : ""}
      ${delBtn}
    </div>`;
  }).join("");
}

async function runDeleteChatMessages(dryRun) {
  const platform = $("#del-chat-platform").value;
  const chatName = $("#del-chat-name").value.trim();
  const includeL2 = !!$("#del-chat-include-l2")?.checked;
  const includeVaults = !!(debugModeEnabled && $("#del-chat-include-vaults")?.checked);
  const endpoint = dryRun ? "/api/memory/messages/delete/preview" : "/api/memory/messages/delete";
  const res = await apiJson(endpoint, {
    method: "POST",
    body: JSON.stringify({
      platform,
      chat_name: chatName,
      include_l2: includeL2,
      include_vaults: includeVaults,
      confirm: !dryRun,
    }),
  });
  const targetLbl = chatName ? `${platform} / „${chatName}”` : platform;
  const l2Part = includeL2 ? ` oraz <strong>${res.l2 ?? 0}</strong> powiązanych wątków L2` : "";
  if (dryRun) {
    $("#del-chat-result").innerHTML = `<div class="alert alert-info">
      Podgląd (${esc(targetLbl)}): <strong>${res.messages}</strong> wiadomości, <strong>${res.digests}</strong> streszczeń${l2Part} (razem: ${res.total}). Loginy aplikacji pozostaną nietknięte.
    </div>`;
    $("#btn-del-chat-exec").disabled = res.total === 0;
  } else {
    $("#del-chat-result").innerHTML = `<div class="alert alert-ok">
      Usunięto <strong>${res.messages}</strong> wiadomości, <strong>${res.digests}</strong> streszczeń${l2Part} z ${esc(targetLbl)}. Loginy czatów zachowane.
    </div>`;
    $("#btn-del-chat-exec").disabled = true;
    showToast(`Usunięto ${res.total} rekordów czatów (${targetLbl})`);
    if (activeTab === "system" && activeSubtabs.system === "cleanup") await loadCleanupTab();
    else await loadMemory();
  }
}

function switchCleanupSubtab(sub, { syncHash = true } = {}) {
  cleanupActiveSubtab = sub || "selective";
  activeSubtabs.cleanup = cleanupActiveSubtab;
  try { sessionStorage.setItem("alfred_subtab_cleanup", cleanupActiveSubtab); } catch {}
  $$("#cleanup-subtabs .subtab-btn").forEach((b) => b.classList.toggle("active", b.dataset.cleanupSubtab === cleanupActiveSubtab));
  $$(".cleanup-panel").forEach((p) => p.classList.toggle("active", p.id === `cleanup-panel-${cleanupActiveSubtab}`));
  if (cleanupActiveSubtab === "nuke") {
    runWipeAllDatabases(true).catch(() => {});
  }
}

async function loadCleanupTab() {
  const st = await apiJson("/api/memory/stats");
  if (typeof st.vaults_accessible === "boolean") setDebugModeUI(st.vaults_accessible);
  if (!$("#purge-start").value) setPresetRange(60);

  const chatApps = st.chat_apps || {};
  const msgTot = (chatApps.whatsapp?.messages_total ?? 0) + (chatApps.messenger?.messages_total ?? 0) + (chatApps.signal?.messages_total ?? 0);
  const digTot = st.messages?.digests_total ?? 0;
  const proRemCnt = st.proactive?.reminders_count ?? 0;
  const proNotifCnt = st.proactive?.notifications_count ?? 0;

  const bioSt = st.biometrics || {};
  const setText = (sel, txt) => { const el = $(sel); if (el) el.textContent = txt; };
  setText("#sel-cnt-l1", `${st.l1?.total ?? 0} wypowiedzi + bufor RAM`);
  setText("#sel-cnt-l2", `${st.l2?.total ?? 0} wątków rozmów`);
  setText("#sel-cnt-l3", `${st.l3?.total ?? 0} faktów (${st.l3?.total_household ?? 0} wspólnych)`);
  setText("#sel-cnt-kg", `${st.kg?.entities ?? 0} encji • ${st.kg?.relations ?? 0} relacji`);
  setText("#sel-cnt-messages", `${msgTot} wiadomości (WA: ${chatApps.whatsapp?.messages_total ?? 0}, Msg: ${chatApps.messenger?.messages_total ?? 0}, Sig: ${chatApps.signal?.messages_total ?? 0})`);
  setText("#sel-cnt-digests", `${digTot} streszczeń (${st.messages?.digests_action_today ?? 0} aktywnych dziś)`);
  setText("#sel-cnt-proactive", `${proRemCnt} przypomnień • ${proNotifCnt} powiadomień`);
  setText("#sel-cnt-router", `${st.router_training?.examples ?? 0} przykładów • ${st.router_training?.pending_queue ?? 0} w kolejce`);
  setText("#sel-cnt-kb_jobs", "Historia uruchomień hourly / nightly / weekly");
  setText("#sel-cnt-biometrics", `${bioSt.profiles ?? 0} wzorców • ${bioSt.wav_samples ?? 0} WAV • ${bioSt.unknown_clusters ?? 0} klastrów Osoba# (${bioSt.cluster_wav_samples ?? 0} WAV) • ${bioSt.inbox_clips ?? 0} w kolejce (${fmtBytesShort(bioSt.size_bytes)})`);

  const kpi = $("#cleanup-kpi-bar");
  if (kpi) {
    kpi.innerHTML = [
      `<span class="pill pill-blue">L1: ${st.l1?.total ?? 0}</span>`,
      `<span class="pill pill-blue">L2: ${st.l2?.total ?? 0}</span>`,
      `<span class="pill pill-blue">L3: ${st.l3?.total ?? 0}</span>`,
      `<span class="pill pill-purple">KG: ${(st.kg?.entities ?? 0) + (st.kg?.relations ?? 0)}</span>`,
      `<span class="pill pill-purple">Czaty: ${msgTot}</span>`,
      `<span class="pill pill-ok">🧬 Biometria: ${bioSt.profiles ?? 0} wz. / ${bioSt.unknown_clusters ?? 0} Osoba# / ${(bioSt.wav_samples ?? 0) + (bioSt.cluster_wav_samples ?? 0)} WAV</span>`,
      `<span class="pill pill-muted">Streszczenia: ${digTot}</span>`,
      `<span class="pill pill-muted">Powiadomienia: ${proNotifCnt}</span>`,
    ].join("");
  }

  // Populate datalist of real chat names for easy deletion without typing from memory
  const dl = $("#del-chat-names-list");
  if (dl) {
    const names = new Set();
    for (const p of ["whatsapp", "messenger", "signal"]) {
      for (const c of (chatApps[p]?.top_chats || [])) {
        if (c.chat_name) names.add(c.chat_name);
      }
    }
    dl.innerHTML = Array.from(names).sort().map((n) => `<option value="${esc(n)}"></option>`).join("");
  }
}

async function runSelectiveWipe(dryRun) {
  const cats = $$(".sel-wipe-cat:checked").map((el) => el.value);
  const clearWebChat = !!$("#sel-wipe-webchat")?.checked;
  const incVaults = !!$("#sel-wipe-include-vaults")?.checked;
  if (!cats.length && !clearWebChat) {
    showToast("Zaznacz przynajmniej jedną kategorię do usunięcia", true);
    return;
  }
  if (!cats.length && clearWebChat) {
    if (dryRun) {
      $("#sel-wipe-result").innerHTML = '<div class="alert alert-info">Podgląd: zostanie wyczyszczona wyłącznie lokalna historia czatu w tej przeglądarce.</div>';
      $("#btn-sel-wipe-exec").disabled = false;
    } else {
      clearChatHistory();
      $("#sel-wipe-result").innerHTML = '<div class="alert alert-ok">Wyczyszczono lokalną historię czatu w przeglądarce.</div>';
      $("#btn-sel-wipe-exec").disabled = true;
      showToast("Wyczyszczono lokalną historię czatu");
    }
    return;
  }
  const ep = dryRun ? "/api/memory/selective-wipe/preview" : "/api/memory/selective-wipe";
  const res = await apiJson(ep, {
    method: "POST",
    body: JSON.stringify({ categories: cats, include_vaults: incVaults, confirm: !dryRun }),
  });
  const c = res.counts || {};
  const parts = Object.entries(c).filter(([k]) => k !== "total").map(([k, v]) => `${k}: ${v}`).join(" • ");
  if (dryRun) {
    const vNote = incVaults ? " (w tym sejfy PRIVATE:*)" : " (sejfy PRIVATE:* nietykalne)";
    $("#sel-wipe-result").innerHTML = `<div class="alert alert-info">
      Podgląd usuwania wybranych kategorii: <strong>${c.total ?? 0}</strong> rekordów (${esc(parts)})${esc(vNote)}${clearWebChat ? " + lokalny czat w przeglądarce" : ""}.<br/>
      <strong>Domownicy i loginy czatów pozostają zachowane.</strong>
    </div>`;
    $("#btn-sel-wipe-exec").disabled = (c.total ?? 0) === 0 && !clearWebChat && !incVaults;
  } else {
    if (clearWebChat) clearChatHistory();
    $("#sel-wipe-result").innerHTML = `<div class="alert alert-ok">
      ✅ Usunięto wybrane kategorie: <strong>${c.total ?? 0}</strong> rekordów (${esc(parts)})${res.redis_l1_flushed ? " + bufor Redis L1" : ""}${clearWebChat ? " + historia czatu" : ""}.
    </div>`;
    $("#btn-sel-wipe-exec").disabled = true;
    showToast(`Usunięto ${c.total ?? 0} rekordów z wybranych kategorii`);
    await loadCleanupTab();
    if (cats.includes("biometrics")) await loadBiometricsStatus({ silent: true });
  }
}

function selectedPurgeLayers() {
  return $$(".purge-layer:checked").map((el) => el.value);
}

async function runPurge(dryRun) {
  const start = $("#purge-start").value;
  const end = $("#purge-end").value;
  const layers = selectedPurgeLayers();
  const zone = $("#purge-zone").value;
  if (!start || !end) { showToast("Wybierz zakres dat Od i Do", true); return; }
  if (!layers.length) { showToast("Zaznacz przynajmniej jedną warstwę pamięci", true); return; }

  const endpoint = dryRun ? "/api/memory/purge/preview" : "/api/memory/purge";
  const res = await apiJson(endpoint, {
    method: "POST",
    body: JSON.stringify({ start, end, layers, zone, confirm: !dryRun }),
  });
  const counts = dryRun ? res.counts : res.deleted;
  const details = Object.entries(counts)
    .filter(([k]) => k !== "total")
    .map(([k, v]) => `${k}: ${v}`)
    .join(", ");

  if (dryRun) {
    $("#purge-result").innerHTML = `<div class="alert alert-info">Podgląd: znaleziono <strong>${counts.total}</strong> rekordów do usunięcia (${esc(details)}). Sejfy <code>PRIVATE:*</code>: 0 (nietykalne).</div>`;
    $("#btn-purge-exec").disabled = counts.total === 0;
  } else {
    $("#purge-result").innerHTML = `<div class="alert alert-ok">Usunięto <strong>${counts.total}</strong> rekordów (${esc(details)}). Bufor Redis L1 wyczyszczony: ${res.redis_l1_flushed ? "TAK" : "NIE"}.</div>`;
    $("#btn-purge-exec").disabled = true;
    showToast(`Usunięto ${counts.total} rekordów z wybranego okresu`);
    await loadMemory();
  }
}

function renderBrowseLineageBanner(layer, q) {
  const bar = $("#browse-lineage-banner");
  if (!bar) return;
  const trimmed = (q || "").trim();
  const isFact = /^fact:\d+$/i.test(trimmed);
  const isSess = /^session:.+$/i.test(trimmed);
  const isPerson = /^person:[a-z0-9_-]+$/i.test(trimmed);
  if (!isFact && !isSess && !isPerson) {
    bar.classList.add("hidden");
    bar.innerHTML = "";
    return;
  }
  if (isPerson) {
    const pid = trimmed.split(":", 2)[1].toLowerCase();
    const prof = findPersonInCache(pid);
    const pname = prof ? `${prof.display_name} (${prof.relation})` : pid;
    const tabs = [
      ["messages", "💬 Czaty"],
      ["l2", "🧵 L2"],
      ["l3", "🧠 L3"],
      ["l1", "🎙️ L1"],
      ["digests", "📋 Streszczenia"],
      ["kg", "🕸️ Relacje KG"],
    ].map(([k, lbl]) =>
      `<button type="button" class="btn btn-sm ${layer === k ? "btn-primary" : "btn-secondary"}" data-lineage-layer="${k}" data-lineage-q="${esc(trimmed)}">${lbl}</button>`
    ).join("");
    bar.classList.remove("hidden");
    bar.innerHTML = `
      <div class="btn-row">
        <span>👤 <strong>Filtr osoby:</strong> <strong>${esc(pname)}</strong> <code>${esc(pid)}</code></span>
        ${tabs}
      </div>
      <div class="btn-row">
        <button type="button" class="btn btn-secondary btn-sm" data-open-person="${esc(pid)}">👥 Profil w Katalogu</button>
        <button type="button" class="btn btn-secondary btn-sm" data-open-person-edit="${esc(pid)}">✏️ Edytuj osobę</button>
        <button type="button" class="btn btn-secondary btn-sm" data-open-person-kg="${esc(pid)}">🕸️ Graf Wiedzy</button>
        <button type="button" class="btn btn-secondary btn-sm" id="btn-browse-clear-lineage">✖ Wyczyść filtr</button>
      </div>`;
    return;
  }
  const refLayer = isFact ? "l3" : "l2";
  const refId = trimmed.split(":", 2)[1];
  const label = isFact ? `Fakt L3 #${refId}` : `Wątek L2 (${refId.slice(0, 32)})`;
  const tabs = [
    ["l3", "🧠 L3"],
    ["l2", "🧵 L2"],
    ["l1", "🎙️ L1"],
    ["messages", "💬 Czaty"],
    ["digests", "📋 Streszczenia"],
  ].map(([k, lbl]) =>
    `<button type="button" class="btn btn-sm ${layer === k ? "btn-primary" : "btn-secondary"}" data-lineage-layer="${k}" data-lineage-q="${esc(trimmed)}">${lbl}</button>`
  ).join("");
  bar.classList.remove("hidden");
  bar.innerHTML = `
    <div class="btn-row">
      <span>🔗 <strong>Filtr źródeł:</strong> <code>${esc(label)}</code></span>
      ${tabs}
    </div>
    <div class="btn-row">
      <button type="button" class="btn btn-secondary btn-sm" data-open-lineage-layer="${refLayer}" data-open-lineage-id="${esc(refId)}">🌳 Pełne drzewo</button>
      <button type="button" class="btn btn-secondary btn-sm" id="btn-browse-clear-lineage">✖ Wyczyść filtr</button>
    </div>`;
}

async function openLineageModal(layer, itemId) {
  if (!debugModeEnabled) {
    showToast("Podgląd drzewa źródeł wymaga trybu Debug", true);
    return;
  }
  const modal = $("#lineage-modal");
  const titleEl = $("#lineage-title");
  const subEl = $("#lineage-subtitle");
  const itemBox = $("#lineage-item-box");
  const jumpsBar = $("#lineage-jumps-bar");
  const bodyEl = $("#lineage-body");
  const reclBtn = $("#btn-lineage-recl");
  if (!modal) return;

  titleEl.textContent = layer === "l3" ? `🔗 Źródła faktu L3 #${itemId}` : `🔗 Źródła wątku L2`;
  subEl.textContent = "Ładuję pełne drzewo pochodzenia (L3 ↔ L2 ↔ L1 / Czaty / Streszczenia)…";
  itemBox.innerHTML = "";
  jumpsBar.innerHTML = "";
  bodyEl.innerHTML = '<div class="muted-note">Pobieram powiązane rekordy z PostgreSQL…</div>';
  reclBtn.classList.add("hidden");
  modal.classList.remove("hidden");

  try {
    if (!personsCache.length) await loadPersonsDirectorySilent();
    const data = await apiJson(`/api/debug/memory/lineage?layer=${encodeURIComponent(layer)}&id=${encodeURIComponent(itemId)}`);
    const it = data.item || {};
    const tok = data.filter_token || "";
    const c = data.counts || {};
    browseRowsCache[String(it.id)] = it;

    reclBtn.dataset.reclLayer = layer;
    reclBtn.dataset.reclId = String(it.id);
    reclBtn.classList.remove("hidden");

    if (layer === "l3") {
      titleEl.textContent = `🔗 Źródła faktu L3 #${it.id}`;
      const fDateStr = fmtDateOnly(it.fact_date || it.ts);
      const fSrcLbl = factDateSourceMeta(it.fact_date_source).label;
      const srcOccPart = it.source_occurred_at && isoDayKey(it.source_occurred_at) !== isoDayKey(it.fact_date || it.ts)
        ? ` • źródło: ${fmtTime(it.source_occurred_at)}` : "";
      const createdPart = it.created_at && isoDayKey(it.created_at) !== isoDayKey(it.fact_date || it.ts)
        ? ` • dodano: ${fmtDateOnly(it.created_at)}` : "";
      subEl.textContent = `Kategoria: ${it.category || "—"} • pewność: ${Number(it.confidence ?? 1).toFixed(2)} • data faktu: ${fDateStr} (${fSrcLbl})${srcOccPart}${createdPart} • źródło tekstowe: ${replaceKnownPhonesPlain(it.source || "—")}`;
      itemBox.innerHTML = `<div class="alert alert-info">
        <div class="dbg-pills" style="margin-bottom:6px">${scopePillHtml(it.scope, it.flags)} <span class="pill pill-blue">${esc(it.category)}</span> <span class="pill pill-muted">📅 ${esc(fDateStr)}</span> ${factDateBadgeHtml(it.fact_date_source)}</div>
        <strong>${renderTextWithKnownPersonsHtml(it.content)}</strong>
      </div>`;
    } else {
      let prettySum = it.summary || "";
      try { prettySum = JSON.stringify(JSON.parse(prettySum), null, 2); } catch {}
      titleEl.textContent = `🔗 Źródła wątku L2: ${replaceKnownPhonesPlain(it.topic || it.session_id)}`;
      const l2CreatedPart = it.created_at && isoDayKey(it.created_at) !== isoDayKey(it.updated_at)
        ? ` • zapisano: ${fmtDateOnly(it.created_at)}` : "";
      subEl.textContent = `session_id: ${it.session_id} • strefa: ${it.zone} • rozmowa: ${fmtTime(it.updated_at)}${l2CreatedPart}`;
      itemBox.innerHTML = `<div class="alert alert-info">
        <div class="dbg-pills" style="margin-bottom:6px">${scopePillHtml(it.scope, it.flags)} <code>${esc(it.zone)}</code>
          ${(it.participants || []).length ? (it.participants || []).map((p) => personLinkPillHtml(p, { allowLink: true })).join(" ") : ""}
        </div>
        <pre class="log-pre" style="max-height:110px;margin-top:4px">${renderTextWithKnownPersonsHtml(prettySum)}</pre>
      </div>`;
    }

    // Quick jump buttons into the main table browser
    const jumps = [];
    if (layer === "l3") {
      jumps.push(`<button type="button" class="chip" data-lineage-jump="l2" data-lineage-q="${esc(tok)}">🧵 Otwórz w L2 (${c.l2 ?? 0})</button>`);
    } else {
      jumps.push(`<button type="button" class="chip" data-lineage-jump="l3" data-lineage-q="${esc(tok)}">🧠 Otwórz wydobyte L3 (${c.l3 ?? 0})</button>`);
    }
    jumps.push(`<button type="button" class="chip" data-lineage-jump="l1" data-lineage-q="${esc(tok)}">🎙️ Otwórz w L1 (${c.l1 ?? 0})</button>`);
    jumps.push(`<button type="button" class="chip" data-lineage-jump="messages" data-lineage-q="${esc(tok)}">💬 Otwórz w Czatach (${c.messages ?? 0})</button>`);
    if ((c.digests ?? 0) > 0) {
      jumps.push(`<button type="button" class="chip" data-lineage-jump="digests" data-lineage-q="${esc(tok)}">📋 Otwórz w Streszczeniach (${c.digests})</button>`);
    }
    jumpsBar.innerHTML = `<span class="muted-note">Przejdź do tabeli:</span> ${jumps.join(" ")}`;

    const sections = [];

    // 1. L2 Threads (for L3 facts)
    if (layer === "l3") {
      const l2s = data.l2_threads || [];
      const l2Rows = l2s.map((t) => {
        const isV = String(t.scope || "").startsWith("PRIVATE:");
        let sumText = t.summary || "";
        try {
          const parsed = JSON.parse(sumText);
          sumText = [parsed.topic, ...(parsed.decisions || []), ...(parsed.open_questions || [])].filter(Boolean).join(" • ") || sumText;
        } catch {}
        return `<div class="lineage-entry ${isV ? "is-vault" : ""}">
          <div class="lineage-entry-meta">
            ${scopePillHtml(t.scope, t.flags)}
            <code>${esc(t.zone)}</code>
            <span class="pill pill-blue">${esc(t.relation_type)}</span>
            <span>${fmtTime(t.updated_at)}</span>
            <button type="button" class="btn btn-secondary btn-sm" style="margin-left:auto" data-open-lineage-layer="l2" data-open-lineage-id="${esc(t.session_id)}">🔍 Drzewo tego L2</button>
            <button type="button" class="btn btn-secondary btn-sm" data-lineage-jump="l2" data-lineage-q="session:${esc(t.session_id)}">Otwórz L2 →</button>
          </div>
          <strong>${renderTextWithKnownPersonsHtml(t.topic || t.session_id)}</strong>
          <div class="muted-note mt-4">${renderTextWithKnownPersonsHtml(sumText.slice(0, 320))}</div>
        </div>`;
      }).join("");
      sections.push(`<div class="lineage-section">
        <div class="lineage-section-head">
          <span class="lineage-section-title">🧵 Źródłowe wątki L2 (${l2s.length})</span>
          ${l2s.length ? `<button type="button" class="btn btn-secondary btn-sm" data-lineage-jump="l2" data-lineage-q="${esc(tok)}">Filtruj tabelę L2 →</button>` : ""}
        </div>
        ${l2s.length ? `<div class="lineage-list">${l2Rows}</div>` : '<div class="muted-note">Brak bezpośrednich wpisów w <code>memory_l3_sources</code> dla tego faktu (sprawdź źródło tekstowe lub sugestie poniżej).</div>'}
      </div>`);
    }

    // 2. Derived L3 Facts (for L2 threads)
    if (layer === "l2") {
      const l3s = data.l3_facts || [];
      for (const f of l3s) browseRowsCache[String(f.id)] = f;
      const l3Rows = l3s.map((f) => {
        const isV = String(f.scope || "").startsWith("PRIVATE:") || (f.flags || []).includes("SECRET");
        return `<div class="lineage-entry ${isV ? "is-vault" : ""}">
          <div class="lineage-entry-meta">
            ${scopePillHtml(f.scope, f.flags)}
            <span class="pill pill-blue">${esc(f.category)}</span>
            <span class="pill pill-muted">📅 ${esc(fmtDateOnly(f.fact_date || f.ts))}</span>
            ${factDateBadgeHtml(f.fact_date_source)}
            <span class="pill pill-muted">${esc(f.relation_type)}</span>
            <span>conf: ${Number(f.confidence ?? 1).toFixed(2)}</span>
            <button type="button" class="btn btn-secondary btn-sm" style="margin-left:auto" data-open-lineage-layer="l3" data-open-lineage-id="${esc(f.id)}">🔍 Drzewo L3</button>
            <button type="button" class="btn btn-secondary btn-sm" data-recl-layer="l3" data-recl-id="${esc(f.id)}">🏷️</button>
          </div>
          <div>${renderTextWithKnownPersonsHtml(f.content)}</div>
        </div>`;
      }).join("");
      sections.push(`<div class="lineage-section">
        <div class="lineage-section-head">
          <span class="lineage-section-title">🧠 Wydobyte fakty L3 z tego wątku (${l3s.length})</span>
          ${l3s.length ? `<button type="button" class="btn btn-secondary btn-sm" data-lineage-jump="l3" data-lineage-q="${esc(tok)}">Filtruj tabelę L3 →</button>` : ""}
        </div>
        ${l3s.length ? `<div class="lineage-list">${l3Rows}</div>` : '<div class="muted-note">Ten wątek L2 nie ma jeszcze powiązanych faktów L3.</div>'}
      </div>`);
    }

    // 3. Raw L1 Utterances (voice / web chat transcripts)
    const l1s = data.l1_utterances || [];
    const l1Rows = l1s.map((u) => {
      const isV = String(u.scope || "").startsWith("PRIVATE:");
      const refHtml = u.text_refined && u.text_refined !== u.text
        ? `<div class="muted-note mt-4"><strong>refined:</strong> ${esc(u.text_refined)}</div>` : "";
      return `<div class="lineage-entry ${isV ? "is-vault" : ""}">
        <div class="lineage-entry-meta">
          <span>${fmtTime(u.ts)}</span>
          ${scopePillHtml(u.scope, u.flags)}
          <code>${esc(u.zone)}</code>
          <strong>${esc(u.speaker)}</strong>
          ${u.node_id ? `<span>(${esc(u.node_id)})</span>` : ""}
        </div>
        <div>${esc(u.text)}${refHtml}</div>
      </div>`;
    }).join("");
    sections.push(`<div class="lineage-section">
      <div class="lineage-section-head">
        <span class="lineage-section-title">🎙️ Źródłowe wypowiedzi L1 (${l1s.length})</span>
        ${l1s.length ? `<button type="button" class="btn btn-secondary btn-sm" data-lineage-jump="l1" data-lineage-q="${esc(tok)}">Filtruj tabelę L1 →</button>` : ""}
      </div>
      ${l1s.length ? `<div class="lineage-list">${l1Rows}</div>` : '<div class="muted-note">Brak surowych wypowiedzi głosowych/czatowych L1 przypiętych do tego źródła.</div>'}
    </div>`);

    // 4. Archived Chat Messages (WhatsApp / Messenger / Signal)
    const chats = data.chat_messages || [];
    for (const m of chats) browseRowsCache[String(m.id)] = m;
    const chatRows = chats.map((m) => {
      const isV = String(m.scope || "").startsWith("PRIVATE:");
      const platIcon = m.platform === "whatsapp" ? "💚" : (m.platform === "messenger" ? "💙" : "💬");
      const kindTag = m.kind === "voice" ? '<span class="pill pill-warn">🎙️ głosówka F25</span>' : (m.kind === "image" ? '<span class="pill pill-blue">🖼️ zdjęcie</span>' : (m.kind === "video" ? '<span class="pill pill-purple">🎬 wideo</span>' : (m.kind === "file" ? '<span class="pill pill-muted">📎 plik</span>' : `<code>${esc(m.kind)}</code>`)));
      const thumb = chatThumbHtml(m);
      const senderHtml = m.sender_person_id
        ? personLinkPillHtml(m.sender_person_id, { label: m.sender_name || m.sender_person_id })
        : `<span>${esc(m.sender_name)}</span>`;
      return `<div class="lineage-entry ${isV ? "is-vault" : ""}">
        <div class="lineage-entry-meta">
          <span>${fmtTime(m.ts)}</span>
          <span class="pill pill-purple">${platIcon} ${esc(m.platform)}</span>
          ${scopePillHtml(m.scope, m.flags)}
          <strong>${renderTextWithKnownPersonsHtml(m.chat_name)}</strong>
          <span>•</span> ${senderHtml}
          ${kindTag}
        </div>
        <div class="${thumb ? "chat-msg-media-row mt-4" : ""}">${thumb}<div>${renderTextWithKnownPersonsHtml(m.content)}</div></div>
      </div>`;
    }).join("");
    sections.push(`<div class="lineage-section">
      <div class="lineage-section-head">
        <span class="lineage-section-title">💬 Źródłowe wiadomości czatów (${chats.length})</span>
        ${chats.length ? `<button type="button" class="btn btn-secondary btn-sm" data-lineage-jump="messages" data-lineage-q="${esc(tok)}">Filtruj Archiwum czatów →</button>` : ""}
      </div>
      ${chats.length ? `<div class="lineage-list">${chatRows}</div>` : '<div class="muted-note">Brak wiadomości z WhatsApp / Messenger / Signal przypiętych do tego źródła.</div>'}
    </div>`);

    // 5. Gemma Chat Digests (if any)
    const digs = data.digests || [];
    if (digs.length) {
      const digRows = digs.map((d) => `<div class="lineage-entry">
        <div class="lineage-entry-meta">
          <span>${fmtTime(d.ts)}</span>
          <span class="pill pill-purple">${esc(d.platform)}</span>
          <strong>${renderTextWithKnownPersonsHtml(d.chat_name)}</strong>
          ${d.action_today ? '<span class="pill pill-warn">PILNE DZIŚ</span>' : ""}
          ${d.deadline ? `<code>termin: ${esc(d.deadline)}</code>` : ""}
        </div>
        <div>${renderTextWithKnownPersonsHtml(d.summary)}</div>
      </div>`).join("");
      sections.push(`<div class="lineage-section">
        <div class="lineage-section-head">
          <span class="lineage-section-title">📋 Powiązane streszczenia czatów (${digs.length})</span>
          <button type="button" class="btn btn-secondary btn-sm" data-lineage-jump="digests" data-lineage-q="${esc(tok)}">Filtruj Streszczenia →</button>
        </div>
        <div class="lineage-list">${digRows}</div>
      </div>`);
    }

    // 6. Fallback suggestions if legacy L3 has no formal memory_l3_sources link yet
    const infL2 = data.inferred_l2 || [];
    const infCh = data.inferred_chats || [];
    if (layer === "l3" && !(data.l2_threads || []).length && (infL2.length || infCh.length)) {
      const infHtml = [
        ...infL2.map((t) => `<div class="lineage-entry">
          <div class="lineage-entry-meta"><span class="pill pill-warn">sugestia L2</span> <code>${esc(t.zone)}</code> <span>${fmtTime(t.updated_at)}</span>
            <button type="button" class="btn btn-secondary btn-sm" style="margin-left:auto" data-open-lineage-layer="l2" data-open-lineage-id="${esc(t.session_id)}">🔍 Sprawdź L2</button></div>
          <strong>${esc(t.topic || t.session_id)}</strong>
        </div>`),
        ...infCh.map((m) => `<div class="lineage-entry">
          <div class="lineage-entry-meta"><span class="pill pill-warn">sugestia czat</span> <span class="pill pill-purple">${esc(m.platform)}</span> <strong>${esc(m.chat_name)}</strong> • ${esc(m.sender_name)} <span>${fmtTime(m.ts)}</span></div>
          <div>${esc(m.content)}</div>
        </div>`),
      ].join("");
      sections.push(`<div class="lineage-section">
        <div class="lineage-section-head"><span class="lineage-section-title">🔎 Dopasowania pomocnicze (fakt bez jawnego wpisu w memory_l3_sources)</span></div>
        <div class="lineage-list">${infHtml}</div>
      </div>`);
    }

    bodyEl.innerHTML = sections.join("");
  } catch (err) {
    subEl.textContent = "Błąd ładowania drzewa źródeł";
    bodyEl.innerHTML = `<div class="alert alert-err">${esc(err.message)}</div>`;
  }
}

function closeLineageModal() {
  $("#lineage-modal")?.classList.add("hidden");
}

function updateBrowseBatchBar() {
  const bar = $("#browse-batch-bar");
  const cnt = $("#browse-batch-count");
  if (!bar || !cnt) return;
  const n = browseSelectedIds.size;
  const layer = $("#browse-layer")?.value || "l1";
  bar.classList.toggle("hidden", n === 0);
  cnt.innerHTML = `Zaznaczono: <strong>${n}</strong>`;
  const reclBtn = $("#btn-browse-batch-recl");
  if (reclBtn) reclBtn.classList.toggle("hidden", !["l1", "l2", "l3", "messages", "kg"].includes(layer));
  const confBtn = $("#btn-browse-batch-confirm");
  if (confBtn) confBtn.classList.toggle("hidden", layer !== "l3");
  const doneBtn = $("#btn-browse-batch-done");
  if (doneBtn) doneBtn.classList.toggle("hidden", layer !== "digests");
  const snoozeBtn = $("#btn-browse-batch-snooze");
  if (snoozeBtn) snoozeBtn.classList.toggle("hidden", layer !== "digests");
  const dismissBtn = $("#btn-browse-batch-dismiss");
  if (dismissBtn) dismissBtn.classList.toggle("hidden", layer !== "digests");
}

function digestStatusPillHtml(status, actionToday, recurrence) {
  const st = String(status || "active");
  const recMap = { daily: "🔁 Codziennie", weekly: "🔁 Co tydzień", monthly: "🔁 Co miesiąc", yearly: "🔁 Co rok" };
  const recBadge = recMap[recurrence] ? ` <span class="pill pill-purple">${recMap[recurrence]}</span>` : "";
  if (st === "done") return `<span class="pill pill-ok">✓ Zrobione</span>${recBadge}`;
  if (st === "dismissed") return `<span class="pill pill-muted">✖ Odrzucone</span>`;
  if (st === "expired") return `<span class="pill pill-muted">⌛ Wygasło</span>`;
  if (st === "snoozed") return `<span class="pill pill-blue">💤 Uśpione</span>${recBadge}`;
  if (actionToday) return `<span class="pill pill-warn">🔥 PILNE DZIŚ</span>${recBadge}`;
  return `<span class="pill pill-muted">Informacyjne</span>${recBadge}`;
}

function openEditItemModal(layer, itemId) {
  const row = browseRowsCache[String(itemId)];
  if (!row) { showToast("Nie znaleziono wpisu do edycji — odśwież listę", true); return; }
  editItemState = { layer, id: itemId, row };
  const modal = $("#edit-item-modal");
  const titleEl = $("#edit-item-title");
  const subEl = $("#edit-item-subtitle");
  const fieldsEl = $("#edit-item-fields");
  const layerNames = { l1: "Wypowiedź L1", l2: "Wątek rozmowy L2", l3: "Fakt pamięci L3", messages: "Wiadomość z czatu", digests: "Streszczenie / zadanie z czatu" };
  titleEl.textContent = `✏️ Edycja: ${layerNames[layer] || layer}`;
  subEl.textContent = `ID: ${itemId} • Zakres: ${row.scope || "HOUSEHOLD"}`;

  if (layer === "l1") {
    fieldsEl.innerHTML = `
      <div class="grid-2" style="gap:8px">
        <div class="edit-field-row"><label>Strefa</label><input type="text" id="ed-zone" value="${esc(row.zone || "")}" /></div>
        <div class="edit-field-row"><label>Mówca</label><input type="text" id="ed-speaker" value="${esc(row.speaker || "")}" /></div>
      </div>
      <div class="edit-field-row"><label>Treść transkrypcji</label><textarea id="ed-text" rows="5" required>${esc(row.text_refined || row.text || "")}</textarea></div>`;
  } else if (layer === "l2") {
    fieldsEl.innerHTML = `
      <div class="grid-2" style="gap:8px">
        <div class="edit-field-row"><label>Temat wątku</label><input type="text" id="ed-topic" value="${esc(row.topic || "")}" /></div>
        <div class="edit-field-row"><label>Strefa</label><input type="text" id="ed-zone" value="${esc(row.zone || "")}" /></div>
      </div>
      <div class="edit-field-row"><label>Uczestnicy (po przecinku)</label><input type="text" id="ed-participants" value="${esc((row.participants || []).join(", "))}" /></div>
      <div class="edit-field-row"><label>Streszczenie L2 (JSON lub tekst)</label><textarea id="ed-summary" rows="6">${esc(row.summary || "")}</textarea></div>`;
  } else if (layer === "l3") {
    const fDateIso = String(row.fact_date || "").slice(0, 10);
    const metaDates = [
      row.source_occurred_at ? `źródło: ${fmtTime(row.source_occurred_at)}` : "",
      row.created_at ? `dodano do bazy: ${fmtTime(row.created_at)}` : "",
    ].filter(Boolean).join(" • ");
    fieldsEl.innerHTML = `
      <div class="edit-field-row"><label>Treść faktu L3 (embedding 1024-dim zostanie przeliczony automatycznie)</label><textarea id="ed-content" rows="4" required>${esc(row.content || "")}</textarea></div>
      <div class="grid-3" style="gap:8px">
        <div class="edit-field-row"><label>Kategoria</label><input type="text" id="ed-category" value="${esc(row.category || "other")}" /></div>
        <div class="edit-field-row"><label>Źródło</label><input type="text" id="ed-source" value="${esc(row.source || "")}" /></div>
        <div class="edit-field-row"><label>📅 Data faktu <span class="muted-note">(puste = auto)</span></label><input type="date" id="ed-fact-date" value="${esc(fDateIso)}" /></div>
      </div>
      ${metaDates ? `<div class="muted-note mt-4">${esc(metaDates)}</div>` : ""}
      <label class="chk mt-4"><input type="checkbox" id="ed-confirmed" ${row.confirmed ? "checked" : ""} /> Fakt potwierdzony (confirmed)</label>`;
  } else if (layer === "messages") {
    fieldsEl.innerHTML = `
      <div class="grid-2" style="gap:8px">
        <div class="edit-field-row"><label>Nazwa czatu</label><input type="text" id="ed-chat-name" value="${esc(row.chat_name || "")}" /></div>
        <div class="edit-field-row"><label>Nadawca</label><input type="text" id="ed-sender-name" value="${esc(row.sender_name || "")}" /></div>
      </div>
      <div class="edit-field-row"><label>Treść wiadomości</label><textarea id="ed-content" rows="5" required>${esc(row.content || "")}</textarea></div>`;
  } else if (layer === "digests") {
    const stOpts = ["active", "done", "snoozed", "expired", "dismissed"].map((s) =>
      `<option value="${s}" ${(row.status || "active") === s ? "selected" : ""}>${s}</option>`
    ).join("");
    const recOpts = [["none", "Jednorazowe (wygasa)"], ["daily", "Codziennie"], ["weekly", "Co tydzień"], ["monthly", "Co miesiąc"], ["yearly", "Co rok"]].map(([v, l]) =>
      `<option value="${v}" ${(row.recurrence || "none") === v ? "selected" : ""}>${l}</option>`
    ).join("");
    fieldsEl.innerHTML = `
      <div class="edit-field-row"><label>Streszczenie / treść sprawy</label><textarea id="ed-summary" rows="4" required>${esc(row.summary || "")}</textarea></div>
      <div class="grid-2" style="gap:8px">
        <div class="edit-field-row"><label>Termin (np. 2026-12-27 lub puste)</label><input type="text" id="ed-deadline" value="${esc(row.deadline || "")}" /></div>
        <div class="edit-field-row"><label>Status</label><select id="ed-status">${stOpts}</select></div>
      </div>
      <div class="grid-2" style="gap:8px">
        <div class="edit-field-row"><label>Powtarzalność</label><select id="ed-recurrence">${recOpts}</select></div>
        <div class="edit-field-row" style="display:flex;align-items:flex-end;padding-bottom:6px">
          <label class="chk"><input type="checkbox" id="ed-action-today" ${row.action_today ? "checked" : ""} /> 🔥 Wymaga działania dziś (action_today)</label>
        </div>
      </div>`;
  }
  modal.classList.remove("hidden");
}

function closeEditItemModal() {
  editItemState = null;
  $("#edit-item-modal")?.classList.add("hidden");
}

async function saveEditItem(e) {
  e.preventDefault();
  if (!editItemState) return;
  const { layer, id } = editItemState;
  let updates = {};
  if (layer === "l1") {
    updates = { zone: $("#ed-zone").value.trim(), speaker: $("#ed-speaker").value.trim(), text: $("#ed-text").value.trim() };
  } else if (layer === "l2") {
    updates = { topic: $("#ed-topic").value.trim(), zone: $("#ed-zone").value.trim(), participants: $("#ed-participants").value.trim(), summary: $("#ed-summary").value.trim() };
  } else if (layer === "l3") {
    updates = {
      content: $("#ed-content").value.trim(),
      category: $("#ed-category").value.trim(),
      source: $("#ed-source").value.trim(),
      fact_date: ($("#ed-fact-date")?.value || "").trim(),
      confirmed: !!$("#ed-confirmed").checked,
    };
  } else if (layer === "messages") {
    updates = { chat_name: $("#ed-chat-name").value.trim(), sender_name: $("#ed-sender-name").value.trim(), content: $("#ed-content").value.trim() };
  } else if (layer === "digests") {
    updates = {
      summary: $("#ed-summary").value.trim(),
      deadline: $("#ed-deadline").value.trim(),
      status: $("#ed-status").value,
      recurrence: $("#ed-recurrence").value,
      action_today: !!$("#ed-action-today").checked,
    };
  }
  await apiJson("/api/debug/memory/item/update", {
    method: "POST",
    body: JSON.stringify({ layer, id, updates }),
  });
  closeEditItemModal();
  showToast("Zapisano zmiany w pamięci");
  await loadMemoryBrowse();
}

async function deleteMemoryItems(layer, ids) {
  if (!ids || !ids.length) return;
  const msg = ids.length === 1
    ? `Trwale usunąć wpis ${layer.toUpperCase()} (${ids[0]})?`
    : `Trwale usunąć ${ids.length} zaznaczonych wpisów z warstwy ${layer.toUpperCase()}?`;
  if (!confirm(msg)) return;
  const res = await apiJson("/api/debug/memory/item/delete", {
    method: "POST",
    body: JSON.stringify({ layer, ids }),
  });
  showToast(`Usunięto ${res.deleted ?? 0} wpis(ów) z ${layer.toUpperCase()}`);
  await Promise.all([loadMemoryBrowse(), loadMemory()]);
}

function chatThumbHtml(r) {
  if (!r || !r.has_media) return "";
  const url = `/api/media/message/${encodeURIComponent(r.id)}?thumb=1&w=320&h=320`;
  return `<div class="chat-thumb-wrap"><img class="chat-msg-thumb" loading="lazy" decoding="async" src="${url}" alt="${esc(r.content || "Zdjęcie z czatu")}" title="Kliknij, aby powiększyć zdjęcie" data-lightbox-msg="${esc(r.id)}" onerror="this.closest('.chat-thumb-wrap').innerHTML='<span class=\\'pill pill-muted\\'>🖼️ niedostępne</span>'" /></div>`;
}

function openMediaLightbox(msgId) {
  const modal = $("#media-lightbox-modal");
  const img = $("#lightbox-img");
  if (!modal || !img) return;
  const row = browseRowsCache[String(msgId)] || null;
  const fullUrl = `/api/media/message/${encodeURIComponent(msgId)}?thumb=0`;
  img.src = fullUrl;
  const dl = $("#lightbox-download");
  if (dl) {
    dl.href = fullUrl;
    const ext = row && row.media_mime === "image/png" ? "png" : (row && row.media_mime === "image/webp" ? "webp" : "jpg");
    dl.download = `alfred-chat-${msgId}.${ext}`;
  }
  $("#lightbox-title").textContent = row ? `🖼️ ${row.chat_name || "Zdjęcie z czatu"}` : `🖼️ Zdjęcie #${msgId}`;
  $("#lightbox-meta").innerHTML = row
    ? `${scopePillHtml(row.scope, row.flags)} <span class="pill pill-purple">${esc(row.platform)}</span> • ${row.sender_person_id ? personLinkPillHtml(row.sender_person_id, { label: row.sender_name || row.sender_person_id }) : esc(row.sender_name || "—")} • ${fmtTime(row.ts)}`
    : `Wiadomość #${esc(msgId)}`;
  $("#lightbox-caption").textContent = row && row.content ? row.content : "";
  modal.classList.remove("hidden");
}

function closeMediaLightbox() {
  const modal = $("#media-lightbox-modal");
  if (modal) modal.classList.add("hidden");
  const img = $("#lightbox-img");
  if (img) img.removeAttribute("src");
}

async function loadMemoryBrowse() {
  if (!debugModeEnabled) return;
  if (!personsCache.length) await loadPersonsDirectorySilent();
  const layer = $("#browse-layer").value;
  const scope = $("#browse-scope") ? $("#browse-scope").value : "";
  const zone = $("#browse-zone").value;
  const q = $("#browse-q").value.trim();
  const dateFrom = ($("#browse-date-from")?.value || "").trim();
  const dateTo = ($("#browse-date-to")?.value || "").trim();
  const mediaChips = $("#browse-media-chips");
  if (mediaChips) {
    mediaChips.classList.toggle("hidden", layer !== "messages");
  }
  browseSelectedIds.clear();
  updateBrowseBatchBar();
  const data = await apiJson(
    `/api/debug/memory/browse?layer=${encodeURIComponent(layer)}&scope=${encodeURIComponent(scope)}&zone=${encodeURIComponent(zone)}&limit=100&q=${encodeURIComponent(q)}&date_from=${encodeURIComponent(dateFrom)}&date_to=${encodeURIComponent(dateTo)}`
  );
  const rows = data.rows || [];
  browseRowsCache = {};
  for (const r of rows) browseRowsCache[String(r.id)] = r;
  const cntPill = $("#browse-count-pill");
  if (cntPill) cntPill.textContent = `${rows.length} wyników`;
  renderBrowseLineageBanner(layer, q);
  const head = $("#browse-thead");
  const body = $("#browse-tbody");

  if (layer === "l1") {
    head.innerHTML = '<tr><th style="width:28px"><input type="checkbox" id="browse-chk-all" title="Zaznacz wszystkie" /></th><th>Czas</th><th>Zakres / Strefa</th><th>Mówca</th><th>Tekst fast / refined</th><th>Wątek L2 &amp; Akcje</th></tr>';
    body.innerHTML = rows.map((r) => {
      const refLine = r.text_refined && r.text_refined !== r.text
        ? `<div class="muted-note"><strong>refined:</strong> ${esc(r.text_refined)}</div>` : "";
      const l2Tag = r.session_id
        ? `<div class="btn-row" style="flex-wrap:nowrap;gap:4px"><span class="pill pill-ok pill-link" data-lineage-layer="l2" data-lineage-q="session:${esc(r.session_id)}" title="Kliknij, aby zobaczyć ten wątek L2">🧵 ${esc(r.session_id.slice(0, 26))}</span>
           <button type="button" class="btn btn-secondary btn-sm" data-open-lineage-layer="l2" data-open-lineage-id="${esc(r.session_id)}" title="Drzewo wątku L2">🔍</button></div>`
        : `<span class="pill pill-warn">⏳ czeka na L2</span>`;
      return `<tr>
        <td><input type="checkbox" class="browse-row-chk" value="${esc(r.id)}" /></td>
        <td class="col-time">${fmtTime(r.ts)}</td>
        <td>${scopePillHtml(r.scope, r.flags)}<div class="mt-4"><code>${esc(r.zone)}</code></div><div class="muted-note">${esc(r.node_id || "—")}</div></td>
        <td class="col-speaker">${personLinkPillHtml(r.speaker, { allowLink: true, platform: "voice" })}</td>
        <td>${esc(r.text)}${refLine}</td>
        <td style="white-space:nowrap">${l2Tag}<div class="muted-note mt-4">${esc(r.stt_fast || "—")} / ${esc(r.stt_refined || "—")} • conf: ${r.confidence ?? "—"}</div>
            <div class="btn-row mt-4">
              <button type="button" class="btn btn-secondary btn-sm" data-edit-item-layer="l1" data-edit-item-id="${esc(r.id)}" title="Edytuj wypowiedź L1">✏️</button>
              <button type="button" class="btn btn-secondary btn-sm" data-recl-layer="l1" data-recl-id="${esc(r.id)}" title="Zmień poziom prywatności">🏷️</button>
              <button type="button" class="btn btn-danger btn-sm" data-del-item-layer="l1" data-del-item-id="${esc(r.id)}" title="Usuń wypowiedź L1">🗑️</button>
            </div></td>
      </tr>`;
    }).join("") || '<tr><td colspan="6" class="muted-note">Brak wpisów L1</td></tr>';
  } else if (layer === "redis_l1") {
    head.innerHTML = "<tr><th>Czas</th><th>Strefa</th><th>Mówca</th><th>Bufor RAM (redis-l1)</th></tr>";
    body.innerHTML = rows.map((r) => `<tr>
      <td class="col-time">${r.ts ? fmtTime(r.ts * 1000) : "—"}</td><td><code>${esc(r.zone)}</code></td>
      <td class="col-speaker">${personLinkPillHtml(r.speaker)}</td><td>${esc(r.text)}</td>
    </tr>`).join("") || '<tr><td colspan="4" class="muted-note">Bufor RAM Redis L1 jest pusty</td></tr>';
  } else if (layer === "l2") {
    head.innerHTML = '<tr><th style="width:28px"><input type="checkbox" id="browse-chk-all" title="Zaznacz wszystkie" /></th><th>Data rozmowy</th><th>Zakres / Strefa &amp; Powiązania</th><th>Temat / Uczestnicy</th><th>Streszczenie i Akcje</th></tr>';
    body.innerHTML = rows.map((r) => {
      let prettySum = r.summary || "";
      try { prettySum = JSON.stringify(JSON.parse(prettySum), null, 2); } catch {}
      const updDay = isoDayKey(r.updated_at);
      const startDay = isoDayKey(r.started_at);
      const crtDay = isoDayKey(r.created_at);
      const spanNote = startDay && updDay && startDay !== updDay
        ? `<div class="muted-note">od: ${fmtDateOnly(r.started_at)}</div>` : "";
      const savedNote = crtDay && updDay && crtDay !== updDay
        ? `<div class="muted-note" title="Data zapisu wątku L2 w bazie">zapisano: ${fmtDateOnly(r.created_at)}</div>` : "";
      const badges = [
        scopePillHtml(r.scope, r.flags),
        r.has_embedding ? '<span class="pill pill-ok">1024-dim</span>' : '<span class="pill pill-muted">brak vec</span>',
        r.consolidated_at ? '<span class="pill pill-ok">L3 ✓</span>' : '<span class="pill pill-warn">czeka L3</span>',
        r.deep_consolidated_at ? '<span class="pill pill-purple">90d ✓</span>' : '',
        r.needs_recompress ? '<span class="pill pill-err">refined!</span>' : '',
      ].filter(Boolean).join(" ");
      const l1Jump = (r.l1_count ?? 0) > 0
        ? `<span class="pill pill-blue pill-link" data-lineage-layer="l1" data-lineage-q="session:${esc(r.id)}" title="Przejdź do surowych wypowiedzi L1 tego wątku">🎙️ L1: ${r.l1_count}</span>`
        : `<span class="pill pill-muted">🎙️ L1: 0</span>`;
      const chatPlats = (r.chat_platforms || []).length ? ` (${r.chat_platforms.join("/")})` : "";
      const chatJump = (r.chat_msg_count ?? 0) > 0
        ? `<span class="pill pill-purple pill-link" data-lineage-layer="messages" data-lineage-q="session:${esc(r.id)}" title="Przejdź do źródłowych wiadomości czatów tego wątku">💬 Czaty: ${r.chat_msg_count}${esc(chatPlats)}</span>`
        : `<span class="pill pill-muted">💬 Czaty: 0</span>`;
      const digJump = (r.digest_count ?? 0) > 0
        ? `<span class="pill pill-warn pill-link" data-lineage-layer="digests" data-lineage-q="session:${esc(r.id)}" title="Przejdź do powiązanych streszczeń czatów">📋 Streszcz.: ${r.digest_count}</span>`
        : "";
      const l3Jump = (r.l3_count ?? 0) > 0
        ? `<span class="pill pill-ok pill-link" data-lineage-layer="l3" data-lineage-q="session:${esc(r.id)}" title="Przejdź do faktów L3 wydobytych z tego wątku">🧠 L3: ${r.l3_count}</span>`
        : `<span class="pill pill-muted">🧠 L3: 0</span>`;
      return `<tr>
        <td><input type="checkbox" class="browse-row-chk" value="${esc(r.id)}" /></td>
        <td class="col-time"><strong>${fmtTime(r.updated_at)}</strong>${spanNote}${savedNote}<div class="muted-note mt-4"><code>${esc(r.id)}</code></div></td>
        <td><code>${esc(r.zone)}</code><div class="dbg-pills mt-4">${badges}</div>
            <div class="source-bar">${l1Jump}${chatJump}${digJump}${l3Jump}</div>
            <div class="btn-row mt-8">
              <button type="button" class="btn btn-primary btn-sm" data-open-lineage-layer="l2" data-open-lineage-id="${esc(r.id)}" title="Otwórz pełne drzewo źródeł (L1, czaty, streszczenia i fakty L3)">🔍 Źródła</button>
              <button type="button" class="btn btn-secondary btn-sm" data-edit-item-layer="l2" data-edit-item-id="${esc(r.id)}" title="Edytuj temat lub streszczenie L2">✏️</button>
              <button type="button" class="btn btn-secondary btn-sm" data-recl-layer="l2" data-recl-id="${esc(r.id)}" title="Zmień poziom prywatności">🏷️</button>
              <button type="button" class="btn btn-danger btn-sm" data-del-item-layer="l2" data-del-item-id="${esc(r.id)}" title="Usuń wątek L2 (źródłowe L1/czaty zostaną odpięte)">🗑️</button>
            </div></td>
        <td><strong>${renderTextWithKnownPersonsHtml(r.topic)}</strong><div class="quick-prompts mt-4">${(r.participants || []).map((p) => personLinkPillHtml(p, { allowLink: true, platform: (r.chat_platforms && r.chat_platforms[0]) || "whatsapp" })).join(" ") || '<span class="muted-note">—</span>'}</div></td>
        <td><pre class="log-pre" style="max-height:140px">${renderTextWithKnownPersonsHtml(prettySum)}</pre></td>
      </tr>`;
    }).join("") || '<tr><td colspan="5" class="muted-note">Brak wątków L2 dla wybranego filtra</td></tr>';
  } else if (layer === "l3") {
    head.innerHTML = '<tr><th style="width:28px"><input type="checkbox" id="browse-chk-all" title="Zaznacz wszystkie" /></th><th>Data faktu</th><th>Poziom &amp; Kategoria</th><th>Treść faktu i przejście do źródeł (L2 / L1 / Czaty)</th><th>Źródło tekstowe</th><th>Meta &amp; Akcje</th></tr>';
    body.innerHTML = rows.map((r) => {
      const srcL2 = r.source_l2 || [];
      const srcBadges = srcL2.map((s) =>
        `<span class="pill pill-blue pill-link" data-lineage-layer="l2" data-lineage-q="session:${esc(s.session_id)}" title="Przejdź do wątku L2: ${esc(s.session_id)}">🧵 [${esc(s.zone)}] ${esc((s.topic || s.session_id || "").slice(0, 34))} (${esc(s.relation_type)})</span>`
      ).join(" ");
      const l2Pill = srcL2.length > 0
        ? `<span class="pill pill-blue pill-link" data-lineage-layer="l2" data-lineage-q="fact:${esc(r.id)}" title="Otwórz wszystkie źródłowe wątki L2 tego faktu">🧵 L2: ${srcL2.length}</span>`
        : `<span class="pill pill-muted">🧵 L2: 0</span>`;
      const l1Pill = (r.l1_count ?? 0) > 0
        ? `<span class="pill pill-ok pill-link" data-lineage-layer="l1" data-lineage-q="fact:${esc(r.id)}" title="Otwórz źródłowe surowe wypowiedzi L1 tego faktu">🎙️ L1: ${r.l1_count}</span>`
        : "";
      const cPlats = (r.chat_platforms || []).length ? ` (${r.chat_platforms.join("/")})` : "";
      const chatPill = (r.chat_msg_count ?? 0) > 0
        ? `<span class="pill pill-purple pill-link" data-lineage-layer="messages" data-lineage-q="fact:${esc(r.id)}" title="Otwórz źródłowe wiadomości WA/Messenger/Signal tego faktu">💬 Czaty: ${r.chat_msg_count}${esc(cPlats)}</span>`
        : "";
      const flagsLine = (r.flags || []).length ? `<div class="mt-4">${r.flags.map((fl) => `<span class="pill pill-warn">${esc(fl)}</span>`).join(" ")}</div>` : "";
      const hiddenLine = (r.hidden_from || []).length ? `<div class="muted-note mt-4">ukryte przed: ${esc(r.hidden_from.join(", "))}</div>` : "";
      const ownerBadge = r.owner_id ? `<div class="mt-4">${personLinkPillHtml(r.owner_id)}</div>` : "";
      const fDay = isoDayKey(r.fact_date || r.ts);
      const srcDay = isoDayKey(r.source_occurred_at);
      const crtDay = isoDayKey(r.created_at);
      const srcOccLine = srcDay && srcDay !== fDay
        ? `<div class="muted-note" title="Data oryginalnej rozmowy / wiadomości źródłowej">rozmowa: ${fmtDateOnly(r.source_occurred_at)}</div>` : "";
      const addedLine = crtDay && crtDay !== fDay
        ? `<div class="muted-note" title="Data ekstrakcji i zapisu faktu w bazie">dodano: ${fmtDateOnly(r.created_at)}</div>` : "";
      return `<tr>
      <td><input type="checkbox" class="browse-row-chk" value="${esc(r.id)}" /></td>
      <td class="col-time"><strong>${fmtDateOnly(r.fact_date || r.ts)}</strong><div class="mt-4">${factDateBadgeHtml(r.fact_date_source)}</div>${srcOccLine}${addedLine}</td>
      <td>${scopePillHtml(r.scope, r.flags)}<div class="mt-4"><span class="pill pill-blue">${esc(r.category)}</span></div>${ownerBadge}${flagsLine}${hiddenLine}</td>
      <td>
        <div>${renderTextWithKnownPersonsHtml(r.content)}</div>
        <div class="source-bar">
          <button type="button" class="btn btn-secondary btn-sm" data-open-lineage-layer="l3" data-open-lineage-id="${esc(r.id)}" title="Pokaż pełne drzewo źródeł (L2 → L1 i czaty)">🔍 Źródła</button>
          ${l2Pill}${l1Pill}${chatPill}
        </div>
        ${srcBadges ? `<div class="quick-prompts mt-4">${srcBadges}</div>` : ""}
      </td>
      <td class="muted-note">${renderTextWithKnownPersonsHtml(r.source || "—")}</td>
      <td>${r.has_embedding ? '<span class="pill pill-ok">1024-dim</span>' : '<span class="pill pill-muted">brak</span>'}
          <div class="muted-note mt-4">conf: ${Number(r.confidence ?? 1).toFixed(2)} • ${r.confirmed ? "potw." : "kand."}</div>
          <div class="btn-row mt-4">
            <button type="button" class="btn btn-secondary btn-sm" data-edit-item-layer="l3" data-edit-item-id="${esc(r.id)}" title="Edytuj treść i datę faktu L3">✏️</button>
            <button type="button" class="btn btn-primary btn-sm" data-recl-layer="l3" data-recl-id="${esc(r.id)}" title="Zmień poziom prywatności faktu i powiązanych L2/L1">🏷️</button>
            <button type="button" class="btn btn-danger btn-sm" data-del-item-layer="l3" data-del-item-id="${esc(r.id)}" title="Usuń fakt L3">🗑️</button>
          </div></td>
    </tr>`;
    }).join("") || '<tr><td colspan="6" class="muted-note">Brak faktów L3 dla wybranego filtra</td></tr>';
  } else if (layer === "kg") {
    head.innerHTML = '<tr><th style="width:28px"><input type="checkbox" id="browse-chk-all" title="Zaznacz wszystkie" /></th><th>Data</th><th>Zakres</th><th>Podmiot</th><th>Relacja</th><th>Obiekt</th><th>Akcje</th></tr>';
    body.innerHTML = rows.map((r) => `<tr>
      <td><input type="checkbox" class="browse-row-chk" value="${esc(r.id)}" /></td>
      <td>${fmtTime(r.ts)}</td><td>${scopePillHtml(r.scope)}</td><td>${personLinkPillHtml(r.subject, { plainStrong: true })}</td>
      <td><code>${esc(r.predicate)}</code></td><td>${personLinkPillHtml(r.object, { plainStrong: true })}</td>
      <td><div class="btn-row">
        <button type="button" class="btn btn-secondary btn-sm" data-recl-layer="kg_relation" data-recl-id="${esc(r.id)}">🏷️</button>
        <button type="button" class="btn btn-danger btn-sm" data-del-item-layer="kg" data-del-item-id="${esc(r.id)}">🗑️</button>
      </div></td>
    </tr>`).join("") || '<tr><td colspan="7" class="muted-note">Brak relacji w Grafie Wiedzy</td></tr>';
  } else if (layer === "router") {
    head.innerHTML = '<tr><th style="width:28px"><input type="checkbox" id="browse-chk-all" title="Zaznacz wszystkie" /></th><th>Czas</th><th>Zapytanie</th><th>Etykieta</th><th>Źródło &amp; Akcje</th></tr>';
    body.innerHTML = rows.map((r) => `<tr>
      <td><input type="checkbox" class="browse-row-chk" value="${esc(r.id)}" /></td>
      <td>${fmtTime(r.ts)}</td><td>${esc(r.query)}</td>
      <td><span class="pill pill-purple">${esc(r.label)}</span></td>
      <td><span class="muted-note">${esc(r.source)}</span> <button type="button" class="btn btn-danger btn-sm" data-del-item-layer="router" data-del-item-id="${esc(r.id)}">🗑️</button></td>
    </tr>`).join("") || '<tr><td colspan="5" class="muted-note">Brak przykładów douczania routera</td></tr>';
  } else if (layer === "messages") {
    head.innerHTML = '<tr><th style="width:28px"><input type="checkbox" id="browse-chk-all" title="Zaznacz wszystkie" /></th><th>Data wysłania</th><th>Zakres / Platforma</th><th>Czat / Nadawca</th><th>Typ &amp; Wątek L2</th><th>Treść &amp; Akcje</th></tr>';
    body.innerHTML = rows.map((r) => {
      const l2Link = r.l2_session_id
        ? `<div class="mt-4"><span class="pill pill-ok pill-link" data-lineage-layer="l2" data-lineage-q="session:${esc(r.l2_session_id)}" title="Przejdź do wątku L2 tej wiadomości">🧵 L2</span>
           <button type="button" class="btn btn-secondary btn-sm" data-open-lineage-layer="l2" data-open-lineage-id="${esc(r.l2_session_id)}" title="Otwórz drzewo źródeł wątku L2">🔍</button></div>`
        : '<div class="muted-note mt-4">czeka na L2</div>';
      const senderBadge = r.sender_person_id
        ? personLinkPillHtml(r.sender_person_id, { label: r.sender_name || r.sender_person_id })
        : `${esc(r.sender_name)} <button type="button" class="person-link-pill is-subtle" data-quick-link-plat="${esc(r.platform)}" data-quick-link-sid="${esc(r.sender_id || "")}" data-quick-link-name="${esc(r.sender_name || "")}" title="Przypisz nadawcę do osoby w Katalogu osób">🔗 Przypisz</button>`;
      const thumbHtml = chatThumbHtml(r);
      const kindBadge = r.kind === "image"
        ? `<span class="pill pill-blue">🖼️ ${esc(r.kind)}</span>`
        : (r.kind === "voice" ? `<span class="pill pill-warn">🎙️ ${esc(r.kind)}</span>` : (r.kind === "video" ? `<span class="pill pill-purple">🎬 ${esc(r.kind)}</span>` : (r.kind === "file" ? `<span class="pill pill-muted">📎 ${esc(r.kind)}</span>` : `<code>${esc(r.kind)}</code>`)));
      const ownersArr = Array.isArray(r.seen_by_owners) ? r.seen_by_owners : [];
      const sharedPill = ownersArr.length >= 2
        ? ` <span class="pill pill-ok" title="Zdeduplikowana wiadomość widziana przez oba sparowane konta: ${esc(ownersArr.join(", "))}">👥 ${esc(ownersArr.map((x) => x.charAt(0).toUpperCase() + x.slice(1)).join(" + "))}</span>`
        : "";
      const chatPeer = !r.is_group ? findPersonInCache(r.chat_name) : null;
      const chatTitleHtml = chatPeer
        ? personLinkPillHtml(chatPeer)
        : `<strong>${renderTextWithKnownPersonsHtml(r.chat_name)}</strong>`;
      const sentVal = r.sent_at || r.ts;
      const importedNote = r.created_at && isoDayKey(r.created_at) !== isoDayKey(sentVal)
        ? `<div class="muted-note" title="Data pobrania i zapisania wiadomości w bazie">wczytano: ${fmtDateOnly(r.created_at)}</div>` : "";
      return `<tr>
      <td><input type="checkbox" class="browse-row-chk" value="${esc(r.id)}" /></td>
      <td class="col-time"><strong>${fmtTime(sentVal)}</strong>${importedNote}</td>
      <td>${scopePillHtml(r.scope, r.flags)}<div class="mt-4"><span class="pill pill-purple">${esc(r.platform)}</span>${sharedPill}</div></td>
      <td>${chatTitleHtml}<div class="mt-4">${senderBadge}</div></td>
      <td>${kindBadge}${l2Link}</td>
      <td><div class="${thumbHtml ? "chat-msg-media-row" : ""}">${thumbHtml}<div><div>${renderTextWithKnownPersonsHtml(r.content)}</div>
        <div class="btn-row mt-4">
          <button type="button" class="btn btn-secondary btn-sm" data-open-chat-thread="${esc(r.platform)}" data-chat-id="${esc(r.chat_id || "")}" data-chat-name="${esc(r.chat_name || "")}" title="Otwórz widok wątku w stylu komunikatora (z opcją Ignoruj w L2)">💬 Wątek</button>
          ${r.has_media ? `<button type="button" class="btn btn-secondary btn-sm" data-lightbox-msg="${esc(r.id)}" title="Powiększ zdjęcie">🔍 Powiększ</button>` : ""}
          <button type="button" class="btn btn-secondary btn-sm" data-edit-item-layer="messages" data-edit-item-id="${esc(r.id)}" title="Edytuj wiadomość">✏️</button>
          <button type="button" class="btn btn-secondary btn-sm" data-recl-layer="messages" data-recl-id="${esc(r.id)}" title="Zmień poziom prywatności">🏷️</button>
          <button type="button" class="btn btn-danger btn-sm" data-del-item-layer="messages" data-del-item-id="${esc(r.id)}" title="Usuń wiadomość">🗑️</button>
        </div></div></div></td>
    </tr>`;
    }).join("") || '<tr><td colspan="6" class="muted-note">Brak zarchiwizowanych wiadomości</td></tr>';
  } else {
    head.innerHTML = '<tr><th style="width:28px"><input type="checkbox" id="browse-chk-all" title="Zaznacz wszystkie" /></th><th>Data wiad.</th><th>Zakres / Czat</th><th>Status / Pilność</th><th>Streszczenie (Gemma)</th><th>Termin &amp; Akcje</th></tr>';
    body.innerHTML = rows.map((r) => {
      const expNote = r.expires_at ? `<div class="muted-note">wygasa: ${fmtTime(r.expires_at)}</div>` : "";
      const digTs = r.source_latest_at || r.ts;
      const digAddedNote = r.created_at && isoDayKey(r.created_at) !== isoDayKey(digTs)
        ? `<div class="muted-note" title="Data wygenerowania streszczenia">dodano: ${fmtDateOnly(r.created_at)}</div>` : "";
      const doneQuick = r.status === "active"
        ? `<button type="button" class="btn btn-secondary btn-sm" data-digest-act="done" data-digest-id="${esc(r.id)}" title="Oznacz jako zrobione">✓</button>
           <button type="button" class="btn btn-secondary btn-sm" data-digest-act="snooze" data-digest-id="${esc(r.id)}" title="Uśpij na 24h">💤</button>`
        : "";
      return `<tr>
      <td><input type="checkbox" class="browse-row-chk" value="${esc(r.id)}" /></td>
      <td class="col-time"><strong>${fmtTime(digTs)}</strong>${digAddedNote}</td>
      <td>${scopePillHtml(r.scope)}<div class="mt-4"><strong>${esc(r.platform)}</strong>: ${renderTextWithKnownPersonsHtml(r.chat_name)}</div>${r.owner_user_id ? `<div class="mt-4">${personLinkPillHtml(r.owner_user_id)}</div>` : ""}</td>
      <td>${digestStatusPillHtml(r.status, r.action_today, r.recurrence)}</td>
      <td>${renderTextWithKnownPersonsHtml(r.summary)}</td>
      <td><code>${esc(r.deadline || "—")}</code>${expNote}
        <div class="btn-row mt-4">
          ${doneQuick}
          <button type="button" class="btn btn-secondary btn-sm" data-edit-item-layer="digests" data-edit-item-id="${esc(r.id)}" title="Edytuj streszczenie / termin / powtarzalność">✏️</button>
          <button type="button" class="btn btn-danger btn-sm" data-del-item-layer="digests" data-del-item-id="${esc(r.id)}" title="Usuń streszczenie">🗑️</button>
        </div></td>
    </tr>`;
    }).join("") || '<tr><td colspan="6" class="muted-note">Brak streszczeń</td></tr>';
  }
}

async function runWipeAll(dryRun) {
  const includeVaults = !!$("#wipe-include-vaults")?.checked;
  const includeBiometrics = !!$("#wipe-include-biometrics")?.checked;
  const phrase = ($("#wipe-confirm-phrase").value || "").trim();
  const endpoint = dryRun ? "/api/memory/wipe-all/preview" : "/api/memory/wipe-all";
  const body = dryRun
    ? { include_vaults: includeVaults, include_biometrics: includeBiometrics }
    : { confirm: true, confirm_phrase: phrase, include_vaults: includeVaults, include_biometrics: includeBiometrics };

  const res = await apiJson(endpoint, { method: "POST", body: JSON.stringify(body) });
  const c = res.counts || {};
  const breakdownParts = [
    `L1: ${c.l1 ?? 0}`,
    `L2: ${c.l2 ?? 0}`,
    `L3 wspólne: ${c.l3_public ?? 0}`,
    `KG encje: ${c.kg_entities ?? 0}`,
    `KG relacje: ${c.kg_relations ?? 0}`,
    `Wiadomości: ${c.messages ?? 0}`,
    `Streszczenia: ${c.digests ?? 0}`,
    `Router: ${(c.router_queue ?? 0) + (c.router_examples ?? 0)}`,
    `Dreaming jobs: ${c.kb_jobs ?? 0}`,
  ];
  if (includeBiometrics) {
    breakdownParts.push(`Biometria: ${c.biometrics_profiles ?? 0} wz. / ${c.biometrics_samples ?? 0} WAV / ${c.biometrics_inbox ?? 0} inbox`);
  }
  const breakdown = breakdownParts.join(" • ");

  if (dryRun) {
    const vaultNote = includeVaults
      ? "Sejfy PRIVATE:* zostaną dodatkowo wyczyszczone."
      : "Sejfy PRIVATE:* pozostaną nietknięte.";
    const bioNote = includeBiometrics
      ? "Wzorce biometrii głosu i próbki WAV zostaną usunięte."
      : "Wzorce biometrii głosu pozostaną zachowane.";
    $("#wipe-result").innerHTML = `<div class="alert alert-info">
      Podgląd pełnego czyszczenia: <strong>${c.total ?? 0}</strong> rekordów (${esc(breakdown)}) + bufor RAM Redis L1 + strumienie Redis + historia czatu w przeglądarce.<br/>
      ${esc(vaultNote)} ${esc(bioNote)} <strong>Loginy WhatsApp / Messenger / Signal i lista domowników pozostają zachowane.</strong>
    </div>`;
  } else {
    clearChatHistory();
    $("#wipe-confirm-phrase").value = "";
    $("#btn-wipe-exec").disabled = true;
    const extra = [
      `Redis L1: ${res.redis_l1_flushed ? "wyczyszczony" : "—"}`,
      `Orchestrator: ${res.orchestrator_restarted ? "zrestartowany (sesje RAM wyczyszczone)" : "bez restartu"}`,
      res.vaults_wiped ? "Sejfy PRIVATE:* wyczyszczone na ślepo" : "Sejfy PRIVATE:* nietknięte",
      includeBiometrics ? "Biometria głosu: wyczyszczona" : "Biometria głosu: ZACHOWANA",
      "Loginy czatów: ZACHOWANE",
    ].join(" • ");
    $("#wipe-result").innerHTML = `<div class="alert alert-ok">
      Wyczyszczono całą pamięć Alfreda (${c.total ?? 0} rekordów: ${esc(breakdown)}).<br/>${esc(extra)}
    </div>`;
    showToast("Cała pamięć Alfreda została usunięta (loginy czatów zachowane)");
    if (includeBiometrics) await loadBiometricsStatus({ silent: true });
    await loadCleanupTab();
  }
}

function fmtBytesShort(bytes) {
  const n = Number(bytes || 0);
  if (!Number.isFinite(n) || n <= 0) return "0 B";
  if (n >= 1024 * 1024 * 1024) return `${(n / (1024 ** 3)).toFixed(2)} GiB`;
  if (n >= 1024 * 1024) return `${(n / (1024 ** 2)).toFixed(1)} MiB`;
  if (n >= 1024) return `${(n / 1024).toFixed(0)} KiB`;
  return `${n} B`;
}

function renderAllDatabasesCards(data) {
  const wrap = $("#nuke-db-cards");
  if (!wrap) return;
  const pg = data.postgres || {};
  const alf = pg.alfred || {};
  const syn = pg.synapse || {};
  const wa = pg.mautrix_whatsapp || {};
  const fb = pg.mautrix_meta || {};
  const red = data.redis || {};
  const sig = data.signal || {};
  const bio = data.biometrics || {};

  const card = (title, badge, pillCls, lines) => `
    <div class="kpi-card">
      <div class="card-header"><div class="kpi-title">${title}</div><span class="pill ${pillCls}">${esc(badge)}</span></div>
      <div class="kpi-sub mt-4" style="line-height:1.45">${lines.join("<br/>")}</div>
    </div>`;

  wrap.innerHTML = [
    card("🐘 PostgreSQL: alfred", fmtBytesShort(alf.size_bytes), "pill-purple", [
      `Widocznych rekordów: <strong>${alf.total_rows ?? 0}</strong>${alf.vaults_visible ? " (z sejfami)" : " (+ sejfy na ślepo)"}`,
      `L1: ${alf.counts?.memory_l1 ?? 0} • L2: ${alf.counts?.memory_l2 ?? 0} • L3: ${alf.counts?.memory_l3 ?? 0} • Czaty: ${alf.counts?.messages_archive ?? 0}`,
      `Osoby: ${alf.persons_total ?? 0} (własne: ${alf.persons_custom ?? 0})`,
    ]),
    card("🕸️ PostgreSQL: synapse", syn.available ? fmtBytesShort(syn.size_bytes) : "niedostępna", syn.available ? "pill-blue" : "pill-muted", syn.available ? [
      `Tabele: <strong>${syn.tables ?? 0}</strong> • Pokoje: <strong>${syn.counts?.rooms ?? 0}</strong>`,
      `Zdarzenia: <strong>${syn.counts?.events ?? 0}</strong> • Media: <strong>${syn.counts?.media ?? 0}</strong>`,
      `Użytkownicy Matrix: ${syn.counts?.users ?? 0}`,
    ] : [esc(syn.error || "Brak połączenia")]),
    card("💚 PostgreSQL: mautrix_whatsapp", wa.available ? fmtBytesShort(wa.size_bytes) : "niedostępna", wa.available ? "pill-ok" : "pill-muted", wa.available ? [
      `Tabele: <strong>${wa.tables ?? 0}</strong> • Loginy: <strong>${wa.counts?.logins ?? 0}</strong>`,
      `Portale: <strong>${wa.counts?.portals ?? 0}</strong> • Wiadomości: <strong>${wa.counts?.messages ?? 0}</strong>`,
      `Kontakty (ghosts): ${wa.counts?.ghosts ?? 0}`,
    ] : [esc(wa.error || "Brak połączenia")]),
    card("💙 PostgreSQL: mautrix_meta", fb.available ? fmtBytesShort(fb.size_bytes) : "niedostępna", fb.available ? "pill-blue" : "pill-muted", fb.available ? [
      `Tabele: <strong>${fb.tables ?? 0}</strong> • Loginy: <strong>${fb.counts?.logins ?? 0}</strong>`,
      `Portale: <strong>${fb.counts?.portals ?? 0}</strong> • Wiadomości: <strong>${fb.counts?.messages ?? 0}</strong>`,
      `Kontakty (ghosts): ${fb.counts?.ghosts ?? 0}`,
    ] : [esc(fb.error || "Brak połączenia")]),
    card("⚡ Redis (:6379 + L1 RAM :6380)", `${red.total_keys ?? 0} kluczy`, "pill-warn", [
      `Redis główny (:6379): <strong>${red.main_keys ?? 0}</strong> kluczy`,
      `Redis L1 RAM (:6380): <strong>${red.l1_ram_keys ?? 0}</strong> kluczy`,
      `Strumienie, tokeny sync, stan prywatności`,
    ]),
    card("📱 Signal (signal-api)", sig.online ? `${sig.accounts_count ?? 0} kont` : "offline", sig.online ? "pill-blue" : "pill-muted", [
      `Status: <strong>${sig.online ? "online" : "offline"}</strong>`,
      `Sparowane lokalne urządzenia: <strong>${sig.accounts_count ?? 0}</strong>`,
      `Usunięcie tylko lokalne (nie wyrejestrowuje telefonu)`,
    ]),
    card("🧬 Biometria głosu (STRICT_LOCAL)", fmtBytesShort(bio.size_bytes), (bio.total_items || 0) > 0 ? "pill-ok" : "pill-muted", [
      `Wzorce osób: <strong>${bio.profiles ?? 0}</strong> • Próbki WAV: <strong>${bio.wav_samples ?? 0}</strong>`,
      `Nieznani mówcy (Osoba#): <strong>${bio.unknown_clusters ?? 0}</strong> (${bio.cluster_wav_samples ?? 0} WAV)`,
      `Kolejka post factum: <strong>${bio.inbox_clips ?? 0}</strong> klipów (/data/voiceprints)`,
    ]),
  ].join("");
}

function updateNukeButtonState() {
  const phrase = ($("#nuke-confirm-phrase")?.value || "").trim().toUpperCase();
  const anySelected = !!(
    $("#nuke-alfred-db")?.checked ||
    $("#nuke-bridges-db")?.checked ||
    $("#nuke-redis")?.checked ||
    $("#nuke-signal")?.checked ||
    $("#nuke-biometrics")?.checked
  );
  if ($("#btn-nuke-exec")) {
    $("#btn-nuke-exec").disabled = phrase !== "USUN WSZYSTKO" || !anySelected;
  }
}

async function runWipeAllDatabases(dryRun) {
  const payload = {
    wipe_alfred_db: !!$("#nuke-alfred-db")?.checked,
    reset_persons: !!$("#nuke-reset-persons")?.checked,
    wipe_bridges_db: !!$("#nuke-bridges-db")?.checked,
    wipe_redis: !!$("#nuke-redis")?.checked,
    wipe_signal: !!$("#nuke-signal")?.checked,
    wipe_biometrics: !!$("#nuke-biometrics")?.checked,
  };
  if (!dryRun) {
    payload.confirm = true;
    payload.confirm_phrase = ($("#nuke-confirm-phrase")?.value || "").trim();
  }
  const ep = dryRun ? "/api/system/wipe-all-databases/preview" : "/api/system/wipe-all-databases";
  const btn = $("#btn-nuke-exec");
  if (!dryRun) {
    if (btn) btn.disabled = true;
    $("#nuke-result").innerHTML = '<div class="alert alert-info">⏳ Zatrzymywanie usług, czyszczenie wszystkich wybranych baz danych, odtwarzanie kont Matrix i ponowny start kontenerów (może to potrwać 15–40 s)…</div>';
  }
  const res = await apiJson(ep, { method: "POST", body: JSON.stringify(payload) });
  if (dryRun) {
    renderAllDatabasesCards(res);
    const selectedLabels = [];
    if (payload.wipe_alfred_db) selectedLabels.push(`alfred (${res.postgres?.alfred?.total_rows ?? 0} wid. + sejfy)`);
    if (payload.wipe_bridges_db) selectedLabels.push(`synapse + mautrix_whatsapp + mautrix_meta`);
    if (payload.wipe_redis) selectedLabels.push(`Redis (${res.redis?.total_keys ?? 0} kluczy)`);
    if (payload.wipe_signal) selectedLabels.push(`Signal (${res.signal?.accounts_count ?? 0} kont)`);
    if (payload.wipe_biometrics) selectedLabels.push(`Biometria (${res.biometrics?.profiles ?? 0} wz. / ${res.biometrics?.unknown_clusters ?? 0} Osoba# / ${(res.biometrics?.wav_samples ?? 0) + (res.biometrics?.cluster_wav_samples ?? 0)} WAV / ${res.biometrics?.inbox_clips ?? 0} inbox)`);
    if (payload.reset_persons) selectedLabels.push(`reset katalogu osób do domyślnych`);
    $("#nuke-result").innerHTML = `<div class="alert alert-info">
      Podgląd Factory Reset: wybrane cele — <strong>${esc(selectedLabels.join(" • ") || "brak")}</strong>.<br/>
      Aby wykonać pełne czyszczenie, wpisz dokładnie <code>USUN WSZYSTKO</code> w polu powyżej.
    </div>`;
    updateNukeButtonState();
    return;
  }

  clearChatHistory();
  if ($("#nuke-confirm-phrase")) $("#nuke-confirm-phrase").value = "";
  updateNukeButtonState();
  const lines = [];
  if (res.alfred_db && !res.alfred_db.skipped) {
    lines.push(`🐘 PostgreSQL <code>alfred</code>: wyczyszczono ${res.alfred_db.tables_count ?? 18} tabel (w tym sejfy)${res.alfred_db.persons_reset_to_defaults ? " + przywrócono domyślny katalog osób" : ""}`);
  }
  if (res.sibling_dbs && Object.keys(res.sibling_dbs).length) {
    const sb = Object.entries(res.sibling_dbs)
      .map(([db, r]) => `${db}: ${r.wiped ? `OK (${r.tables_dropped ?? 0} tabel)` : `błąd: ${r.error || "?"}`}`)
      .join(" • ");
    lines.push(`🌉 Bazy mostków: ${esc(sb)}`);
  }
  if (res.synapse_reprovision && !res.synapse_reprovision.skipped) {
    lines.push(
      res.synapse_reprovision.reprovisioned
        ? `🔑 Synapse: wyczyszczono media i automatycznie odtworzono konta <code>@przemek</code>, <code>@marta</code> oraz <code>MATRIX_SYNC_ACCOUNTS</code> w <code>.env</code>`
        : `⚠️ Synapse re-provisioning: ${esc(res.synapse_reprovision.error || res.synapse_reprovision.reason || "niepełny")}`
    );
  }
  if (payload.wipe_redis) {
    lines.push(`⚡ Redis: główny=${res.redis?.main_flushed ? "FLUSHALL OK" : "błąd"}, L1 RAM=${res.redis?.l1_flushed ? "FLUSHALL OK" : "błąd"}`);
  }
  if (payload.wipe_signal) {
    lines.push(`📱 Signal: ${esc(res.signal?.results?.signal?.status || res.signal?.error || "wyczyszczono")}`);
  }
  if (payload.wipe_biometrics && res.biometrics && !res.biometrics.skipped) {
    lines.push(`🧬 Biometria głosu: usunięto ${res.biometrics.profiles_deleted ?? 0} wzorców, ${res.biometrics.wav_samples_deleted ?? 0} próbek WAV i ${res.biometrics.inbox_clips_deleted ?? 0} klipów inbox`);
  }
  if ((res.services_started || []).length) {
    lines.push(`🔄 Ponownie uruchomione kontenery: <code>${esc(res.services_started.join(", "))}</code>`);
  }
  if ((res.errors || []).length) {
    lines.push(`⚠️ Ostrzeżenia: ${esc(res.errors.join("; "))}`);
  }
  $("#nuke-result").innerHTML = `<div class="alert ${res.ok ? "alert-ok" : "alert-warn"}">
    <strong>${res.ok ? "✅ Factory Reset wszystkich baz danych zakończony pomyślnie!" : "⚠️ Factory Reset zakończony z ostrzeżeniami"}</strong>
    <div class="mt-4" style="line-height:1.5">${lines.join("<br/>")}</div>
  </div>`;
  showToast(res.ok ? "Wyczyszczono wszystkie bazy danych — system gotowy na czysto!" : "Czyszczenie baz zakończone z ostrzeżeniami", !res.ok);
  if (payload.wipe_biometrics) await loadBiometricsStatus({ silent: true });
  await Promise.all([loadCleanupTab(), runWipeAllDatabases(true).catch(() => {})]);
}

// ---------------------------------------------------------------------------
// CASCADING PRIVACY RECLASSIFICATION MODAL (L3 -> L2 -> L1 & chats / L2 / L1 / KG)
// ---------------------------------------------------------------------------

async function ensureVisibilityPresets() {
  if (visibilityPresetsCache) return visibilityPresetsCache;
  try {
    const res = await apiJson("/api/memory/visibility-presets");
    visibilityPresetsCache = res.presets || [];
  } catch {
    visibilityPresetsCache = [
      { id: "public", label: "🌍 Publiczny (Goście, Bliscy, Rodzina)", scope: "HOUSEHOLD", flags: ["PUBLIC", "RELATIVES", "CARETAKER"], hidden_from: [], description: "Widoczny przy gościach, bliskich i rodzinie." },
      { id: "relatives", label: "👴 Bliscy (RELATIVES)", scope: "HOUSEHOLD", flags: ["RELATIVES", "CARETAKER"], hidden_from: [], description: "Widoczny przy dziadkach i rodzinie dalszej." },
      { id: "caretaker", label: "🧸 Opiekunka (CARETAKER)", scope: "HOUSEHOLD", flags: ["CARETAKER"], hidden_from: [], description: "Widoczny przy opiekunce i domownikach." },
      { id: "family", label: "👨‍👩‍👦 Rodzina (FAMILY / HOUSEHOLD)", scope: "HOUSEHOLD", flags: [], hidden_from: [], description: "Wspólne domowe (Przemek i Marta)." },
      { id: "family_adults", label: "🔞 Tylko dorośli domownicy", scope: "HOUSEHOLD", flags: ["HIDE_FROM_CHILDREN"], hidden_from: ["romek"], description: "Ukryte przy CHILDREN_PRESENT." },
      { id: "private_przemek", label: "🔐 Sejf Przemka (PRIVATE:przemek)", scope: "PRIVATE:przemek", flags: [], hidden_from: ["marta", "romek"], description: "Tylko SOLO_PRZEMEK lub Signal 1:1." },
      { id: "secret_przemek", label: "🗝️ Tajny Sejf Przemka (SECRET)", scope: "PRIVATE:przemek", flags: ["SECRET", "HIDE_FROM_CHILDREN"], hidden_from: ["marta", "romek"], description: "Tajny sejf z flagą SECRET." },
      { id: "private_marta", label: "🔐 Sejf Marty (PRIVATE:marta)", scope: "PRIVATE:marta", flags: [], hidden_from: ["przemek", "romek"], description: "Tylko SOLO_MARTA lub Signal 1:1." },
      { id: "secret_marta", label: "🗝️ Tajny Sejf Marty (SECRET)", scope: "PRIVATE:marta", flags: ["SECRET", "HIDE_FROM_CHILDREN"], hidden_from: ["przemek", "romek"], description: "Tajny sejf z flagą SECRET." },
    ];
  }
  return visibilityPresetsCache;
}

function getReclPayload(dryRun) {
  if (!reclState) return null;
  const scope = $("#recl-scope").value;
  const flags = $$(".recl-flag:checked").map((el) => el.value);
  const hidden_from = ($("#recl-hidden-from").value || "").split(",").map((s) => s.trim()).filter(Boolean);
  const known_to = ($("#recl-known-to").value || "").split(",").map((s) => s.trim()).filter(Boolean);
  const base = {
    layer: reclState.layer,
    preset: reclState.selectedPreset || null,
    scope,
    flags,
    hidden_from,
    known_to,
    cascade: $("#recl-cascade").checked,
    dry_run: !!dryRun,
  };
  if (Array.isArray(reclState.itemIds) && reclState.itemIds.length) {
    base.item_ids = reclState.itemIds;
  } else {
    base.item_id = reclState.itemId;
  }
  return base;
}

async function refreshReclassifyPreview() {
  const payload = getReclPayload(true);
  if (!payload) return;
  const box = $("#recl-impact-box");
  box.innerHTML = '<div class="muted-note">Sprawdzam powiązane rekordy (L3 ↔ L2 ↔ L1 / KG)…</div>';
  try {
    const res = await apiJson("/api/memory/reclassify", { method: "POST", body: JSON.stringify(payload) });
    const c = res.counts || {};
    const parts = [
      c.l3 ? `<strong>${c.l3}</strong> fakt(ów) L3` : null,
      c.l2 ? `<strong>${c.l2}</strong> wątków L2` : null,
      c.l1 ? `<strong>${c.l1}</strong> wypowiedzi L1` : null,
      c.messages ? `<strong>${c.messages}</strong> wiadomości czatów` : null,
      c.kg_entities ? `<strong>${c.kg_entities}</strong> encji KG` : null,
      c.kg_relations ? `<strong>${c.kg_relations}</strong> relacji KG` : null,
    ].filter(Boolean);
    const l2List = (res.affected?.l2 || []).slice(0, 4).map((x) => `<li><code>${esc(x.zone)}</code> ${esc(x.topic || x.session_id)} <span class="muted-note">(było: ${esc(x.old_scope)})</span></li>`).join("");
    const l3List = (res.affected?.l3 || []).slice(0, 3).map((x) => `<li>#${esc(x.id)}: ${esc(x.content)}</li>`).join("");
    box.innerHTML = `<div class="alert alert-ok">
      <strong>Podgląd kaskady → ${esc(res.target?.label || payload.scope)}:</strong><br/>
      Zaktualizowanych rekordów: ${parts.join(" • ") || "0"} (razem: <strong>${res.total ?? 0}</strong>).
      ${l2List ? `<ul style="margin:6px 0 0 18px;font-size:12px">${l2List}</ul>` : ""}
      ${reclState.layer !== "l3" && l3List ? `<ul style="margin:6px 0 0 18px;font-size:12px">${l3List}</ul>` : ""}
    </div>`;
  } catch (err) {
    box.innerHTML = `<div class="alert alert-err">Błąd podglądu: ${esc(err.message)}</div>`;
  }
}

async function openReclassifyModal({ layer, itemId = null, itemIds = null, label, scope = "HOUSEHOLD", flags = [], hidden_from = [], known_to = [] }) {
  const presets = await ensureVisibilityPresets();
  const isBatch = Array.isArray(itemIds) && itemIds.length > 0;
  reclState = { layer, itemId, itemIds: isBatch ? itemIds : null, label, selectedPreset: null };

  const layerNames = {
    l3: "Fakt L3 (z kaskadą do L2, L1 i czatów)",
    l2: "Wątek L2 (z kaskadą do L1, czatów i faktów L3)",
    l1: "Wypowiedź L1 (z kaskadą do wątku L2 i faktów L3)",
    kg_entity: "Encja Grafu Wiedzy (z kaskadą do jej relacji)",
    kg_relation: "Relacja Grafu Wiedzy",
  };
  $("#recl-title").textContent = isBatch
    ? `🏷️ Masowe przekwalifikowanie (${itemIds.length} poz.): ${layerNames[layer] || layer}`
    : `🏷️ Przekwalifikuj: ${layerNames[layer] || layer}`;
  $("#recl-subtitle").textContent = isBatch
    ? `Zaznaczono ${itemIds.length} rekordów warstwy ${layer.toUpperCase()} • Kaskada dotyczy wszystkich powiązanych wątków i źródeł`
    : `ID: ${itemId} • Obecnie: ${scope}${(flags || []).length ? " [" + flags.join(", ") + "]" : ""}`;
  $("#recl-item-preview").innerHTML = `${scopePillHtml(scope, flags)} <span style="margin-left:6px">${esc(label || "")}</span>`;

  // KG only supports scope (HOUSEHOLD / PRIVATE:*), hide L3-specific presets softly or keep clear
  const isKg = layer === "kg_entity" || layer === "kg_relation";
  const listToShow = isKg
    ? presets.filter((p) => p.id === "family" || String(p.id || "").startsWith("private_"))
    : presets;

  $("#recl-presets-grid").innerHTML = listToShow.map((p) => {
    const isV = String(p.scope || "").startsWith("PRIVATE:");
    return `<button type="button" class="recl-preset-btn ${isV ? "is-vault" : ""}" data-pick-preset="${esc(p.id)}">
      <div class="recl-preset-title">${esc(p.label)}</div>
      <div class="recl-preset-desc">${esc(p.description || "")}</div>
    </button>`;
  }).join("");

  $("#recl-scope").value = scope || "HOUSEHOLD";
  $$(".recl-flag").forEach((cb) => { cb.checked = (flags || []).includes(cb.value); });
  $("#recl-hidden-from").value = (hidden_from || []).join(", ");
  $("#recl-known-to").value = (known_to || []).join(", ");
  $("#recl-cascade").checked = true;
  $("#reclassify-modal").classList.remove("hidden");
  await refreshReclassifyPreview();
}

function closeReclassifyModal() {
  reclState = null;
  $("#reclassify-modal").classList.add("hidden");
}

// ---------------------------------------------------------------------------
// TAB 3B: KNOWLEDGE GRAPH (KG) — INTERACTIVE CANVAS2D + INSPECTOR + CRUD
// ---------------------------------------------------------------------------

const KG_COLORS = window.KG_KIND_COLORS || {
  person: "#38bdf8",
  place: "#10b981",
  event: "#f59e0b",
  object: "#a78bfa",
  organization: "#14b8a6",
  topic: "#94a3b8",
};

function renderKgLegend() {
  const wrap = $("#kg-legend");
  if (!wrap) return;
  const colorMode = kgExplorer ? kgExplorer.settings.colorMode : "kind";
  if (colorMode === "scope") {
    const hhAdults = window.AlfredHousehold?.adults?.() || [];
    const vaultCols = ["#f43f5e", "#c084fc", "#f59e0b", "#38bdf8", "#f472b6"];
    const items = [
      ["#10b981", "🏠 HOUSEHOLD"],
      ...(hhAdults.length
        ? hhAdults.map((m, idx) => [vaultCols[idx % vaultCols.length], `🔐 PRIVATE:${m.id}`])
        : [["#f43f5e", "🔐 PRIVATE:przemek"], ["#c084fc", "🔐 PRIVATE:marta"]]),
    ];
    wrap.innerHTML = items.map(([col, lbl]) => `<span class="kg-legend-pill" style="color:${col};border-color:${col}66;cursor:default"><span class="kg-legend-dot" style="background:${col}"></span>${esc(lbl)}</span>`).join("");
    return;
  }
  if (colorMode === "community") {
    const comms = kgExplorer ? new Set(kgExplorer.nodes.map((n) => n.community)).size : 0;
    wrap.innerHTML = `<span class="kg-legend-pill" style="color:#bae6fd;border-color:#38bdf866;cursor:default">🧩 Wykryte społeczności: ${comms} (kolor = klaster połączeń)</span>`;
    return;
  }
  const hidden = kgExplorer ? kgExplorer.settings.hiddenKinds : new Set();
  const labels = {
    person: "Osoba",
    place: "Miejsce",
    event: "Wydarzenie",
    object: "Obiekt",
    organization: "Instytucja",
    topic: "Temat",
  };
  wrap.innerHTML = Object.entries(KG_COLORS).map(([k, col]) => {
    const off = hidden.has(k);
    return `<span class="kg-legend-pill ${off ? "is-hidden" : ""}" data-kg-toggle-kind="${k}" style="color:${col};border-color:${col}55">
      <span class="kg-legend-dot" style="background:${col}"></span>${labels[k] || k}
    </span>`;
  }).join("") + `<span class="kg-legend-pill" style="color:#fda4af;border-color:#f43f5e66;cursor:default" title="Czerwona przerywana obwódka oznacza węzeł/relację z prywatnego sejfu PRIVATE:*">🔐 Sejf</span>`;
}

function switchKgSubtab(tab, { syncHash = true } = {}) {
  kgActiveSubtab = tab || "entities";
  activeSubtabs.kg = kgActiveSubtab;
  try { sessionStorage.setItem("alfred_subtab_kg", kgActiveSubtab); } catch {}
  $$("#kg-subtabs .subtab-btn").forEach((b) => b.classList.toggle("active", b.dataset.kgSubtab === kgActiveSubtab));
  $$(".kg-subpanel").forEach((p) => p.classList.toggle("active", p.id === `kg-subpanel-${kgActiveSubtab}`));
}

function renderKgAnalytics(entities, relations) {
  const box = $("#kg-analytics-box");
  if (!box) return;
  const byKind = {};
  for (const e of entities) byKind[e.kind] = (byKind[e.kind] || 0) + 1;
  const kindHtml = Object.entries(byKind).sort((a, b) => b[1] - a[1]).map(([k, cnt]) => {
    const col = KG_COLORS[k] || "#94a3b8";
    return `<div class="kv-row"><span class="kv-key" style="color:${col}">● ${esc(k)}</span><span class="kv-val">${cnt}</span></div>`;
  }).join("") || '<div class="muted-note">Brak danych</div>';

  const nodes = kgExplorer ? kgExplorer.nodes : [];
  const topHubs = [...nodes].sort((a, b) => b.degree - a.degree).slice(0, 8);
  const hubsHtml = topHubs.map((n) =>
    `<button type="button" class="kg-rel-chip" data-kg-flyto-node="${esc(n.id)}"><strong>${esc(n.name)}</strong> <span class="muted-note">(${esc(n.kind)} • ${n.degree} poł.)</span></button>`
  ).join("") || '<div class="muted-note">Brak węzłów</div>';

  const orphans = nodes.filter((n) => n.degree === 0).slice(0, 8);
  const orphansHtml = orphans.length
    ? orphans.map((n) => `<button type="button" class="chip" data-kg-flyto-node="${esc(n.id)}">${esc(n.name)}</button>`).join(" ")
    : '<span class="pill pill-ok">Brak osieroconych encji 🎉</span>';
  const confirmedCnt = relations.filter((r) => r.confirmed).length;

  box.innerHTML = `
    <div class="subcard">
      <div class="kpi-title">Rozkład typów encji (${entities.length})</div>
      <div class="kv-list mt-8">${kindHtml}</div>
      <div class="kv-row mt-8"><span class="kv-key">Potwierdzone relacje</span><span class="kv-val">${confirmedCnt} / ${relations.length}</span></div>
    </div>
    <div class="subcard">
      <div class="kpi-title">Najważniejsze huby (kliknij = centruj)</div>
      <div class="mt-4">${hubsHtml}</div>
    </div>
    <div class="subcard">
      <div class="kpi-title">Osierocone encje (0 relacji)</div>
      <div class="quick-prompts mt-8">${orphansHtml}</div>
    </div>`;
}

function renderKgPathBanner(info) {
  const bar = $("#kg-path-banner");
  if (!bar) return;
  if (!info) {
    bar.classList.add("hidden");
    bar.innerHTML = "";
    return;
  }
  bar.classList.remove("hidden");
  if (!info.found) {
    bar.innerHTML = `<span>🧭 Brak połączenia między <strong>${esc(info.from)}</strong> a <strong>${esc(info.to)}</strong> w obecnym grafie.</span>
      <button type="button" class="btn btn-secondary btn-sm" id="btn-kg-clear-path">✖ Zamknij</button>`;
    return;
  }
  const chainHtml = info.steps.map((s) => {
    const arrow = s.edge.source === s.from ? `→ <code>${esc(s.edge.predicate)}</code> →` : `← <code>${esc(s.edge.predicate)}</code> ←`;
    return `<strong>${esc(s.from)}</strong> ${arrow}`;
  }).join(" ") + ` <strong>${esc(info.to)}</strong>`;
  bar.innerHTML = `<div>🧭 <strong>Najkrótsza ścieżka (${info.hops} ${info.hops === 1 ? "krok" : "kroki"}):</strong> ${chainHtml}</div>
    <button type="button" class="btn btn-secondary btn-sm" id="btn-kg-clear-path">✖ Wyczyść ścieżkę</button>`;
}

let _kgNodeCtxReq = 0;

async function loadKgNodeFactsIntoInspector(nodeName) {
  const slot = $("#kg-insp-l3-slot");
  if (!slot) return;
  const reqId = ++_kgNodeCtxReq;
  const incVaults = debugModeEnabled && $("#kg-include-vaults")?.checked ? 1 : 0;
  try {
    const res = await apiJson(`/api/kg/node-context?name=${encodeURIComponent(nodeName)}&include_vaults=${incVaults}&limit=10`);
    if (reqId !== _kgNodeCtxReq) return;
    const facts = res.l3_facts || [];
    const l2s = res.l2_threads || [];
    for (const f of facts) browseRowsCache[String(f.id)] = f;
    const factsHtml = facts.length
      ? facts.map((f) => {
          const isV = String(f.scope || "").startsWith("PRIVATE:") || (f.flags || []).includes("SECRET");
          return `<div class="kg-fact-card ${isV ? "is-vault" : ""}">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:6px">
              <span>${scopePillHtml(f.scope, f.flags)}</span>
              <div class="btn-row">
                ${debugModeEnabled ? `<button type="button" class="btn btn-secondary btn-sm" data-open-lineage-layer="l3" data-open-lineage-id="${esc(f.id)}" title="Zobacz źródła faktu (L2, L1, czaty)">🔍</button>` : ""}
                <button type="button" class="btn btn-secondary btn-sm" data-recl-layer="l3" data-recl-id="${esc(f.id)}" title="Przekwalifikuj fakt L3 kaskadowo z L2 i L1">🏷️</button>
              </div>
            </div>
            <div class="mt-4">${esc(f.content)}</div>
          </div>`;
        }).join("")
      : '<div class="muted-note mt-4">Brak powiązanych faktów L3 dla tej encji.</div>';
    const l2Html = l2s.length
      ? `<div class="mt-8"><div class="kv-key">Powiązane wątki L2 (${l2s.length}):</div>${l2s.slice(0, 4).map((t) =>
          `<div class="muted-note mt-4">• <code>${esc(t.zone)}</code> ${esc(t.topic || t.session_id)}</div>`
        ).join("")}</div>`
      : "";
    slot.innerHTML = `<div class="kv-key">🧠 Powiązane fakty L3 (${facts.length}):</div>${factsHtml}${l2Html}`;
  } catch (err) {
    if (reqId !== _kgNodeCtxReq) return;
    slot.innerHTML = `<div class="muted-note">Nie udało się pobrać faktów L3: ${esc(err.message)}</div>`;
  }
}

function renderKgInspectorNode(node, neighbors, rels) {
  const insp = $("#kg-inspector");
  if (!insp) return;
  const col = KG_COLORS[node.kind] || "#94a3b8";
  const outRels = rels.filter((r) => r.source === node.id);
  const inRels = rels.filter((r) => r.target === node.id);
  const aliasesHtml = (node.aliases || []).length
    ? `<div class="muted-note mt-4">Aliasy: ${esc(node.aliases.join(", "))}</div>`
    : "";
  const relRow = (r, isOut) => {
    const other = isOut ? r.target : r.source;
    const arrow = isOut ? `→ <code>${esc(r.predicate)}</code> → <strong>${esc(other)}</strong>` : `<strong>${esc(other)}</strong> → <code>${esc(r.predicate)}</code> →`;
    return `<button type="button" class="kg-rel-chip" data-kg-flyto-node="${esc(other)}" title="Przeleć do sąsiada „${esc(other)}”">${arrow}</button>`;
  };
  const otherNodesOpts = (kgExplorer ? kgExplorer.nodes : [])
    .filter((x) => x.id !== node.id)
    .sort((a, b) => a.name.localeCompare(b.name, "pl"))
    .map((x) => `<option value="${esc(x.id)}">${esc(x.name)} (${esc(x.kind)})</option>`)
    .join("");
  const mergeOpts = (kgCache.entities || [])
    .filter((x) => String(x.entity_id) !== String(node.entity_id))
    .sort((a, b) => a.name.localeCompare(b.name, "pl"))
    .map((x) => `<option value="${x.entity_id}">${esc(x.name)} (${esc(x.kind)})</option>`)
    .join("");

  const matchedPerson = node.kind === "person"
    ? (findPersonInCache(node.name) || (node.aliases || []).map((a) => findPersonInCache(a)).find(Boolean) || null)
    : null;
  let kgPersonCardHtml = "";
  if (node.kind === "person") {
    if (matchedPerson) {
      const pmc = matchedPerson.message_counts || {};
      const pPhones = (matchedPerson.phone_numbers || []).map((ph) => `<code>${esc(ph)}</code>`).join(" ") || '<span class="muted-note">brak tel.</span>';
      const pFb = [...(matchedPerson.messenger_names || []), ...(matchedPerson.messenger_ids || [])].slice(0, 2).map((x) => `<span class="pill pill-blue">FB: ${esc(x)}</span>`).join(" ");
      kgPersonCardHtml = `<div class="kg-person-card">
        <div class="card-header" style="margin-bottom:4px">
          <span>👤 <strong>Katalog osób:</strong> ${esc(matchedPerson.display_name)}</span>
          <span class="pill pill-ok">${esc(matchedPerson.relation)}</span>
        </div>
        <div class="muted-note">📱 ${pPhones} ${pFb}</div>
        <div class="btn-row mt-8">
          <button type="button" class="btn btn-primary btn-sm" data-open-person="${esc(matchedPerson.person_id)}">👥 Otwórz profil</button>
          <button type="button" class="btn btn-secondary btn-sm" data-open-person-edit="${esc(matchedPerson.person_id)}">✏️ Edytuj</button>
          <button type="button" class="btn btn-secondary btn-sm" data-open-person-memory="${esc(matchedPerson.person_id)}">💬 Wiad. (${pmc.total ?? 0})</button>
        </div>
      </div>`;
    } else {
      kgPersonCardHtml = `<div class="kg-person-card">
        <div class="muted-note">Osoba <strong>${esc(node.name)}</strong> nie ma jeszcze profilu w Katalogu osób (telefon / WhatsApp / Signal / Messenger).</div>
        <div class="btn-row mt-8">
          <button type="button" class="btn btn-primary btn-sm" data-create-person-from-kg="${esc(node.name)}" data-create-person-aliases="${esc((node.aliases || []).join(", "))}">+ Dodaj do Katalogu osób</button>
        </div>
      </div>`;
    }
  }

  insp.innerHTML = `
    <div class="card-header" style="margin-bottom:4px">
      <strong style="font-size:14.5px;color:#fff">${esc(node.name)}</strong>
      <span class="pill" style="border:1px solid ${col};color:${col}">${esc(node.kind)}</span>
    </div>
    <div class="dbg-pills">${scopePillHtml(node.scope)} <span class="pill pill-muted">Poł.: ${node.degree} (↗${node.outDegree}/↙${node.inDegree})</span> <span class="pill pill-muted">Klaster #${(node.community || 0) + 1}</span></div>
    ${aliasesHtml}
    ${kgPersonCardHtml}
    <div class="btn-row mt-8">
      <button type="button" class="btn btn-primary btn-sm" data-kg-ego-node="${esc(node.id)}">🎯 Ego</button>
      <button type="button" class="btn btn-secondary btn-sm" data-open-timeline-person="${esc(matchedPerson?.person_id || "")}" data-open-timeline-name="${esc(node.name)}" title="Chronologiczna oś czasu encji (L1/L2/L3/Czaty/KG)">🕒 Oś czasu</button>
      <button type="button" class="btn btn-secondary btn-sm" data-kg-pin-node="1">${node.pinned ? "📌 Odepnij" : "📌 Przypnij"}</button>
      <button type="button" class="btn btn-secondary btn-sm" data-kg-add-rel-from="${esc(node.name)}" title="Dodaj nową relację z tym węzłem jako podmiotem">+ Relacja</button>
      ${node.entity_id ? `<button type="button" class="btn btn-secondary btn-sm" data-kg-edit-entity="${node.entity_id}">✏️ Edytuj</button>` : ""}
      ${node.entity_id ? `<button type="button" class="btn btn-secondary btn-sm" data-recl-layer="kg_entity" data-recl-id="${node.entity_id}">🏷️ Zakres</button>` : ""}
    </div>
    ${otherNodesOpts ? `<details class="kg-inline-box">
      <summary class="drawer-summary">🧭 Znajdź najkrótszą ścieżkę stąd… (albo Shift+klik)</summary>
      <div class="inline-controls mt-8">
        <select id="kg-path-target" class="select-sm" style="flex:1">${otherNodesOpts}</select>
        <button type="button" class="btn btn-primary btn-sm" data-kg-run-path="${esc(node.id)}">Szukaj</button>
      </div>
    </details>` : ""}
    ${node.entity_id && mergeOpts ? `<details class="kg-inline-box">
      <summary class="drawer-summary">🔀 Scal duplikat z inną encją…</summary>
      <div class="muted-note mt-4">Przeniesie aliasy i wszystkie relacje z <strong>${esc(node.name)}</strong> do wybranej encji docelowej i usunie ten duplikat.</div>
      <div class="inline-controls mt-8">
        <select id="kg-merge-target" class="select-sm" style="flex:1">${mergeOpts}</select>
        <button type="button" class="btn btn-danger btn-sm" data-kg-merge-src="${node.entity_id}" data-kg-merge-name="${esc(node.name)}">Scal</button>
      </div>
    </details>` : ""}
    ${outRels.length ? `<div class="mt-8"><div class="kv-key">Wychodzące (${outRels.length}):</div>${outRels.map((r) => relRow(r, true)).join("")}</div>` : ""}
    ${inRels.length ? `<div class="mt-8"><div class="kv-key">Przychodzące (${inRels.length}):</div>${inRels.map((r) => relRow(r, false)).join("")}</div>` : ""}
    ${!rels.length ? '<div class="muted-note mt-8">Brak relacji (węzeł osierocony).</div>' : ""}
    <div id="kg-insp-l3-slot" class="mt-8"><div class="muted-note">Ładuję powiązane fakty L3…</div></div>
  `;
  loadKgNodeFactsIntoInspector(node.name);
}

function renderKgInspectorEdge(edge) {
  const insp = $("#kg-inspector");
  if (!insp) return;
  insp.innerHTML = `
    <div class="card-header" style="margin-bottom:4px">
      <strong>🔗 Relacja KG</strong>
      ${edge.confirmed ? '<span class="pill pill-ok">potw.</span>' : '<span class="pill pill-muted">kand.</span>'}
    </div>
    <div>${scopePillHtml(edge.scope)}</div>
    <div class="dbg-item mt-4">
      <button type="button" class="kg-rel-chip" data-kg-flyto-node="${esc(edge.source)}">Podmiot: <strong>${esc(edge.source)}</strong></button>
      <div style="text-align:center;margin:4px 0"><span class="pill pill-blue">${esc(edge.predicate)}</span></div>
      <button type="button" class="kg-rel-chip" data-kg-flyto-node="${esc(edge.target)}">Obiekt: <strong>${esc(edge.target)}</strong></button>
    </div>
    <div class="muted-note mt-4">Źródło: ${esc(edge.created_by || "—")} • ${fmtTime(edge.created_at)}</div>
    ${edge.relation_id ? `<div class="btn-row mt-8">
      <button type="button" class="btn btn-secondary btn-sm" data-kg-edit-rel="${edge.relation_id}">✏️ Edytuj</button>
      <button type="button" class="btn btn-secondary btn-sm" data-recl-layer="kg_relation" data-recl-id="${edge.relation_id}">🏷️ Zakres</button>
      <button type="button" class="btn btn-danger btn-sm" data-kg-del-rel="${edge.relation_id}">🗑️ Usuń</button>
    </div>` : ""}
  `;
}

function renderKgInspectorEmpty(stats = null) {
  const insp = $("#kg-inspector");
  if (!insp) return;
  const hubsHtml = stats && stats.topHubs && stats.topHubs.length
    ? `<div class="mt-8"><div class="kv-key">Główne węzły (huby):</div><div class="quick-prompts mt-4">${stats.topHubs.map((h) => `<button type="button" class="chip" data-kg-flyto-node="${esc(h)}">${esc(h)}</button>`).join("")}</div></div>`
    : "";
  insp.innerHTML = `<div class="kg-inspector-empty">
    <strong>Inspektor grafu</strong>
    <p class="muted-note mt-4">Kliknij dowolny <strong>węzeł</strong> lub <strong>krawędź</strong> na grafie, aby zbadać jego sąsiedztwo, przejść do <em>Ego-Graph</em> lub zmienić zakres prywatności.</p>
    ${hubsHtml}
  </div>`;
}

function ensureKgExplorer() {
  if (kgExplorer) return kgExplorer;
  const canvas = $("#kg-canvas");
  if (!canvas || typeof window.KnowledgeGraphExplorer !== "function") return null;
  kgExplorer = new window.KnowledgeGraphExplorer(canvas, {
    onSelectNode: (n, nbs, rels) => {
      renderKgInspectorNode(n, nbs, rels);
      window.AlfredWorkspace?.onKgNodeSelected?.(n);
    },
    onSelectEdge: (e) => renderKgInspectorEdge(e),
    onClearSelection: () => {
      const hubs = kgExplorer ? [...kgExplorer.nodes].sort((a, b) => b.degree - a.degree).slice(0, 5).map((n) => n.name) : [];
      renderKgInspectorEmpty({ topHubs: hubs });
      window.AlfredWorkspace?.onKgNodeSelected?.(null);
    },
    onPathChange: (info) => renderKgPathBanner(info),
    onStatsChange: (st) => {
      const hud = $("#kg-hud");
      if (hud) {
        const lodStr = st.lodMeta ? st.lodMeta.short : `LOD ${st.lodLevel ?? 0}`;
        hud.textContent = `${lodStr} • ${st.visibleNodes}/${st.totalNodes} węzłów • ${st.visibleEdges}/${st.totalEdges} relacji • Zoom: ${st.zoomPct}% | Shift+klik=ścieżka • 2×klik=pin`;
      }
      $$("#kg-lod-bar .kg-lod-btn").forEach((b) => {
        b.classList.toggle("active", Number(b.dataset.kgLod) === Number(st.lodLevel));
      });
    },
  });
  renderKgLegend();
  return kgExplorer;
}

function resetKgEntityForm() {
  $("#kg-entity-id").value = "";
  $("#kg-entity-kind").value = "person";
  $("#kg-entity-name").value = "";
  $("#kg-entity-aliases").value = "";
  $("#kg-entity-rename-rels").checked = true;
  $("#btn-kg-entity-save").textContent = "💾 Dodaj encję";
  $("#btn-kg-entity-cancel").classList.add("hidden");
}

function resetKgRelForm() {
  $("#kg-rel-id").value = "";
  $("#kg-rel-subject").value = "";
  $("#kg-rel-predicate").value = "";
  $("#kg-rel-object").value = "";
  $("#kg-rel-confirmed").checked = true;
  $("#btn-kg-rel-save").textContent = "💾 Dodaj relację";
  $("#btn-kg-rel-cancel").classList.add("hidden");
}

async function loadKG() {
  const q = $("#kg-filter-q").value.trim();
  const kind = $("#kg-filter-kind").value;
  const incVaults = debugModeEnabled && $("#kg-include-vaults")?.checked ? 1 : 0;
  const data = await apiJson(`/api/kg?q=${encodeURIComponent(q)}&kind=${encodeURIComponent(kind)}&include_vaults=${incVaults}&limit=400`);
  const entities = data.entities || [];
  const relations = data.relations || [];
  kgCache = { entities, relations };

  $("#kg-stats-pill").textContent = `${entities.length} encji • ${relations.length} relacji${data.vaults_included ? " (+ sejfy)" : ""}`;
  if ($("#kg-ent-tab-cnt")) $("#kg-ent-tab-cnt").textContent = String(entities.length);
  if ($("#kg-rel-tab-cnt")) $("#kg-rel-tab-cnt").textContent = String(relations.length);
  $("#kg-entities-datalist").innerHTML = entities.map((e) => `<option value="${esc(e.name)}"></option>`).join("");
  const exp = ensureKgExplorer();
  if (exp) {
    exp.resize();
    if (window.AlfredWorkspace?.applyKgFilters) {
      window.AlfredWorkspace.applyKgFilters(entities, relations);
    } else {
      exp.setData(entities, relations);
    }
    requestAnimationFrame(() => { exp.resize(); exp.fitToView(false); });
    const hubs = [...exp.nodes].sort((a, b) => b.degree - a.degree).slice(0, 5).map((n) => n.name);
    if (!exp.selectedNode && !exp.selectedEdge) renderKgInspectorEmpty({ topHubs: hubs });
  }
  renderKgAnalytics(entities, relations);

  $("#kg-entities-tbody").innerHTML = entities.map((e) => {
    const col = KG_COLORS[e.kind] || "#94a3b8";
    const aliases = (e.aliases || []).length
      ? `<div class="muted-note">aliasy: ${esc(e.aliases.join(", "))}</div>`
      : "";
    const scBadge = String(e.scope || "HOUSEHOLD").startsWith("PRIVATE:") ? ` ${scopePillHtml(e.scope)}` : "";
    let personDirBadge = "";
    if (e.kind === "person") {
      const mp = findPersonInCache(e.name) || (e.aliases || []).map((a) => findPersonInCache(a)).find(Boolean);
      personDirBadge = mp
        ? ` <button type="button" class="person-link-pill" data-open-person="${esc(mp.person_id)}" title="Otwórz w Katalogu osób (${esc(mp.phone_number || mp.relation)})">👤 Katalog</button>`
        : ` <button type="button" class="person-link-pill is-subtle" data-create-person-from-kg="${esc(e.name)}" data-create-person-aliases="${esc((e.aliases || []).join(", "))}" title="Dodaj tę osobę do Katalogu osób">+ Katalog</button>`;
    }
    return `<tr>
      <td><span class="pill" style="border:1px solid ${col};color:${col};background:rgba(15,23,42,0.6)">${esc(e.kind)}</span></td>
      <td><strong class="pill-link" data-kg-flyto-node="${esc(e.name)}" title="Centruj na grafie">${esc(e.name)}</strong>${personDirBadge}${scBadge}${aliases}</td>
      <td><div class="btn-row">
        <button class="btn btn-secondary btn-sm" data-recl-layer="kg_entity" data-recl-id="${e.entity_id}" title="Zmień zakres (kaskadowo z relacjami)">🏷️</button>
        <button class="btn btn-secondary btn-sm" data-kg-edit-entity="${e.entity_id}">✏️</button>
        <button class="btn btn-danger btn-sm" data-kg-del-entity="${e.entity_id}" data-kg-name="${esc(e.name)}">🗑️</button>
      </div></td>
    </tr>`;
  }).join("") || '<tr><td colspan="3" class="muted-note">Brak encji KG</td></tr>';

  $("#kg-relations-tbody").innerHTML = relations.map((r) => {
    const scBadge = String(r.scope || "HOUSEHOLD").startsWith("PRIVATE:") ? ` ${scopePillHtml(r.scope)}` : "";
    return `<tr>
    <td><strong class="pill-link" data-kg-flyto-node="${esc(r.subject_name)}">${esc(r.subject_name)}</strong> <span class="pill pill-blue pill-link" data-kg-flyto-edge="${r.relation_id}" title="Centruj relację na grafie">${esc(r.predicate)}</span> <strong class="pill-link" data-kg-flyto-node="${esc(r.object_name)}">${esc(r.object_name)}</strong>${scBadge}
        <div class="muted-note">${esc(r.created_by)} • ${fmtTime(r.created_at)}</div></td>
    <td><button class="btn btn-sm btn-secondary" data-kg-toggle-rel="${r.relation_id}" title="Przełącz potwierdzenie">
        ${r.confirmed ? '<span class="pill pill-ok">potw.</span>' : '<span class="pill pill-muted">kand.</span>'}
    </button></td>
    <td><div class="btn-row">
      <button class="btn btn-secondary btn-sm" data-recl-layer="kg_relation" data-recl-id="${r.relation_id}" title="Zmień zakres relacji">🏷️</button>
      <button class="btn btn-secondary btn-sm" data-kg-edit-rel="${r.relation_id}">✏️</button>
      <button class="btn btn-danger btn-sm" data-kg-del-rel="${r.relation_id}">🗑️</button>
    </div></td>
  </tr>`;
  }).join("") || '<tr><td colspan="3" class="muted-note">Brak relacji KG</td></tr>';
}

async function saveKgEntity(e) {
  e.preventDefault();
  const entityId = $("#kg-entity-id").value;
  const payload = {
    entity_id: entityId ? Number(entityId) : null,
    kind: $("#kg-entity-kind").value,
    name: $("#kg-entity-name").value.trim(),
    aliases: $("#kg-entity-aliases").value,
    rename_relations: $("#kg-entity-rename-rels").checked,
  };
  const r = await apiJson("/api/kg/entity/save", { method: "POST", body: JSON.stringify(payload) });
  const extra = r.entity?.relations_updated ? ` (zaktualizowano relacje: ${r.entity.relations_updated})` : "";
  showToast(`Zapisano encję „${r.entity?.name}”${extra}`);
  resetKgEntityForm();
  await loadKG();
}

async function saveKgRelation(e) {
  e.preventDefault();
  const relId = $("#kg-rel-id").value;
  const payload = {
    relation_id: relId ? Number(relId) : null,
    subject_name: $("#kg-rel-subject").value.trim(),
    predicate: $("#kg-rel-predicate").value.trim(),
    object_name: $("#kg-rel-object").value.trim(),
    confirmed: $("#kg-rel-confirmed").checked,
  };
  await apiJson("/api/kg/relation/save", { method: "POST", body: JSON.stringify(payload) });
  showToast("Zapisano relację w Grafie Wiedzy");
  resetKgRelForm();
  await loadKG();
}

// ---------------------------------------------------------------------------
// TAB 3C: PERSONS DIRECTORY & CROSS-PANEL PERSON LINKING
// ---------------------------------------------------------------------------

let quickLinkCtx = null;

function _normPhoneSuffix(val) {
  const digits = String(val || "").replace(/\D+/g, "");
  return digits.length >= 9 ? digits.slice(-9) : "";
}

const _TEXT_PHONE_RE = /(?:@whatsapp_\d{9,15}(?::[a-z0-9_.-]+)?|@?(?:\+|00)\d{1,3}(?:[\s\-\u00a0.]?\(?\d{2,4}\)?){2,5}|(?<![0-9:\-/.])\d{3}(?:[\s\-\u00a0]?\d{3}){2}(?![0-9\-/.])|(?<![0-9:\-/.])\d{11,15}(?![0-9\-/.]))(?:\s*\((?:WA|FB|Messenger|Signal|WhatsApp)\))?/gi;
const _ISO_DATE_ONLY_RE = /^\d{4}[-/.]\d{2}[-/.]\d{2}$/;

function _matchPhonePersonInCache(token) {
  if (!token || !personsCache.length) return null;
  const clean = String(token).replace(/\s*\((?:WA|FB|Signal|WhatsApp|Messenger)\)\s*$/i, "").split(":")[0].trim();
  if (_ISO_DATE_ONLY_RE.test(clean)) return null;
  const digits = clean.replace(/\D+/g, "");
  if (digits.length < 9 || digits.length > 15) return null;
  const tail9 = digits.slice(-9);
  const hits = personsCache.filter((p) => (p.phone_numbers || []).some((ph) => _normPhoneSuffix(ph) === tail9));
  return hits.length === 1 ? hits[0] : null;
}

function replaceKnownPhonesPlain(text) {
  const s = String(text ?? "");
  if (!s || !personsCache.length || !/\d/.test(s)) return s;
  return s.replace(_TEXT_PHONE_RE, (m) => {
    const prof = _matchPhonePersonInCache(m);
    return prof ? prof.display_name : m;
  });
}

function renderTextWithKnownPersonsHtml(text) {
  const s = String(text ?? "");
  if (!s) return "";
  if (!personsCache.length || !/\d/.test(s)) return esc(s);
  let out = "";
  let lastIdx = 0;
  _TEXT_PHONE_RE.lastIndex = 0;
  let match;
  while ((match = _TEXT_PHONE_RE.exec(s)) !== null) {
    const prof = _matchPhonePersonInCache(match[0]);
    if (!prof) continue;
    out += esc(s.slice(lastIdx, match.index));
    out += personLinkPillHtml(prof);
    lastIdx = match.index + match[0].length;
  }
  out += esc(s.slice(lastIdx));
  return out;
}

function findPersonInCache(query) {
  if (!query || !personsCache.length) return null;
  if (typeof query === "object" && query.person_id) {
    return personsCache.find((p) => p.person_id === query.person_id) || query;
  }
  const raw = String(query).trim();
  if (!raw) return null;
  const clean = raw.replace(/\s*\((?:WA|FB|Signal|WhatsApp|Messenger)\)\s*$/i, "").trim();
  const low = clean.toLowerCase();
  const ph9 = _normPhoneSuffix(clean);
  for (const p of personsCache) {
    if (p.person_id.toLowerCase() === low) return p;
    if (p.display_name.toLowerCase() === low) return p;
    if (ph9 && (p.phone_numbers || []).some((ph) => _normPhoneSuffix(ph) === ph9)) return p;
    if ((p.whatsapp_ids || []).some((w) => w.toLowerCase() === low)) return p;
    if ((p.messenger_ids || []).some((f) => f.toLowerCase() === low)) return p;
    if ((p.messenger_names || []).some((n) => n.toLowerCase() === low)) return p;
    if ((p.aliases || []).some((a) => a.toLowerCase() === low)) return p;
  }
  return null;
}

function personLinkPillHtml(personOrStr, opts = {}) {
  const raw = typeof personOrStr === "object" && personOrStr ? (personOrStr.display_name || personOrStr.person_id || "") : String(personOrStr || "").trim();
  if (!raw) return '<span class="muted-note">—</span>';
  if (isUnknownClusterId(raw)) {
    const cid = raw.toLowerCase();
    const disp = formatClusterLabel(cid);
    const col = speakerAccentColor(cid);
    return `<button type="button" class="person-link-pill is-cluster" style="--cl-accent:${col}" data-open-cluster="${esc(cid)}" title="Wykryty nieznany mówca (${esc(cid)}) — kliknij, aby odsłuchać pasywne próbki i przypisać wstecz w 🧬 Biometrii głosu"><span class="person-link-ico" aria-hidden="true">🔍</span><span class="person-link-lbl">${esc(disp)}</span></button>`;
  }
  const prof = findPersonInCache(personOrStr);
  if (prof) {
    const lbl = opts.label || prof.display_name;
    const tipParts = [prof.display_name, prof.relation, prof.phone_number || ""].filter(Boolean).join(" • ");
    return `<button type="button" class="person-link-pill" data-open-person="${esc(prof.person_id)}" title="Otwórz w Katalogu osób: ${esc(tipParts)}"><span class="person-link-ico" aria-hidden="true">👤</span><span class="person-link-lbl">${esc(lbl)}</span></button>`;
  }
  if (opts.allowLink && raw.toLowerCase() !== "unknown" && raw.toLowerCase() !== "household" && raw !== "?") {
    return `<button type="button" class="person-link-pill is-subtle" data-quick-link-plat="${esc(opts.platform || "whatsapp")}" data-quick-link-sid="${esc(opts.senderId || "")}" data-quick-link-name="${esc(raw)}" title="Nieznana osoba — kliknij, aby przypisać do Katalogu osób"><span class="person-link-ico" aria-hidden="true">🔗</span><span class="person-link-lbl">${esc(raw)}</span></button>`;
  }
  return opts.plainStrong ? `<strong>${esc(raw)}</strong>` : esc(raw);
}

async function openUnknownClusterInBiometrics(clusterId) {
  const cid = String(clusterId || "").trim().toLowerCase();
  closeMediaLightbox();
  closeLineageModal();
  closeQuickLinkModal();
  switchTab("persons", "clusters");
  await loadBiometricsTab();
  if (cid) {
    setTimeout(() => {
      const card = document.querySelector(`.bio-cluster-card[data-cluster-id="${CSS.escape(cid)}"]`);
      if (card) {
        card.scrollIntoView({ behavior: "smooth", block: "center" });
        card.classList.add("is-cluster-flash");
        setTimeout(() => card.classList.remove("is-cluster-flash"), 1600);
      }
    }, 80);
  }
}

function syncPersonSelectorsAcrossUI() {
  if (!personsCache.length) return;
  // 1. Chat speaker dropdown (#chat-speaker) — always preserve 🧬 Auto (biometria głosu) at top!
  const spSel = $("#chat-speaker");
  if (spSel) {
    const cur = spSel.value || "przemek";
    const opts = ['<option value="auto">🧬 Auto (biometria głosu)</option>'];
    for (const p of personsCache) {
      const icon = p.voice_access === "full" ? "👤" : (p.voice_access === "basic" ? "🗣️" : "🚫");
      const tag = p.voice_access === "none" ? " (blokada)" : (p.voice_access === "basic" ? " (basic)" : "");
      const hasVp = !!(biometricsCache?.profiles_by_id?.[p.person_id]);
      const vpDot = hasVp ? " 🧬" : "";
      opts.push(`<option value="${esc(p.person_id)}">${icon} ${esc(p.display_name)}${tag}${vpDot}</option>`);
    }
    if (!personsCache.some((p) => p.person_id === "gosc")) {
      opts.push('<option value="gosc">🚫 Gość (blokada)</option>');
    }
    spSel.innerHTML = opts.join("");
    if (Array.from(spSel.options).some((o) => o.value === cur)) spSel.value = cur;
    updateChatContextSummary();
  }
  // 2. Proactive recipient dropdowns (#pro-rem-recipient, #pro-sim-recipient)
  for (const selId of ["#pro-rem-recipient", "#pro-sim-recipient"]) {
    const sel = $(selId);
    if (!sel) continue;
    const cur = sel.value || "household";
    const extraOpts = personsCache
      .filter((p) => p.person_id === "przemek" || p.person_id === "marta" || p.phone_number || p.signal_id)
      .map((p) => {
        const phTag = p.phone_number ? ` (${p.phone_number})` : "";
        return `<option value="${esc(p.person_id)}">👤 ${esc(p.display_name)}${esc(phTag)}</option>`;
      });
    sel.innerHTML = `<option value="household">👥 Domownicy (Przemek + Marta)</option>${extraOpts.join("")}`;
    if (Array.from(sel.options).some((o) => o.value === cur)) sel.value = cur;
  }
}

async function loadPersonsDirectorySilent() {
  try {
    const data = await apiJson("/api/persons");
    personsCache = data.persons || [];
    syncPersonSelectorsAcrossUI();
  } catch {
    // non-fatal on startup
  }
}

async function openPersonInDirectory(personId, { edit = false } = {}) {
  const pid = String(personId || "").trim().toLowerCase();
  if (!pid) return;
  closeMediaLightbox();
  closeLineageModal();
  closeQuickLinkModal();
  if (activeTab !== "persons") {
    switchTab("persons");
  }
  await loadPersonsTab();
  if ($("#persons-search") && $("#persons-search").value) $("#persons-search").value = "";
  if ($("#persons-relation-filter") && $("#persons-relation-filter").value) $("#persons-relation-filter").value = "";
  renderPersonsTable();
  const prof = personsCache.find((p) => p.person_id === pid);
  if (edit && prof) {
    openPersonModal(prof);
    return;
  }
  const row = document.querySelector(`tr[data-person-row="${CSS.escape(pid)}"]`);
  if (row) {
    row.scrollIntoView({ behavior: "smooth", block: "center" });
    row.classList.remove("row-highlight");
    void row.offsetWidth;
    row.classList.add("row-highlight");
  }
}

async function openPersonMemory(personId, layer = "messages") {
  const pid = String(personId || "").trim().toLowerCase();
  if (!pid) return;
  closeLineageModal();
  closeQuickLinkModal();
  if (activeTab !== "memory") switchTab("memory", "browser");
  else switchSectionSubtab("memory", "browser");
  await loadMemory();
  if (!debugModeEnabled) {
    showToast("Przeglądanie szczegółowej pamięci wymaga trybu DEBUG (ALFRED_ADMIN_DEBUG=1)", true);
    return;
  }
  $("#browse-layer").value = layer;
  $("#browse-q").value = `person:${pid}`;
  $("#browse-zone").value = "";
  if ($("#browse-scope")) $("#browse-scope").value = "";
  await loadMemoryBrowse();
  $("#memory-debug-browser")?.scrollIntoView({ behavior: "smooth", block: "start" });
}

async function openPersonInKg(personId) {
  const pid = String(personId || "").trim().toLowerCase();
  closeLineageModal();
  closeQuickLinkModal();
  if (!personsCache.length) await loadPersonsDirectorySilent();
  const prof = findPersonInCache(pid);
  const targetName = prof ? (prof.kg_entity_name || prof.display_name) : pid;
  if (activeTab !== "memory" || activeSubtabs.memory !== "kg") switchTab("memory", "kg");
  await loadKG();
  const exp = ensureKgExplorer();
  if (exp && !exp.flyToNode(targetName)) {
    showToast(`Brak węzła „${targetName}” w Grafie Wiedzy — zapisz osobę z opcją synchronizacji KG`, true);
  }
}

function openQuickLinkModal({ platform = "whatsapp", senderId = "", senderName = "", phone = "" }) {
  const modal = $("#quick-link-person-modal");
  if (!modal) return;
  const cleanName = String(senderName || "").replace(/\s*\((?:WA|FB|Signal)\)\s*$/i, "").trim();
  const detectedPhone = phone || (/\+?\d[\d\s-]{7,}/.test(cleanName) ? cleanName : (/\+?\d[\d\s-]{7,}/.test(senderId) ? senderId : ""));
  quickLinkCtx = { platform: platform || "whatsapp", senderId: senderId || "", senderName: cleanName, phone: detectedPhone };
  $("#ql-title").textContent = `🔗 Przypisz nadawcę „${cleanName || senderId || "?"}”`;
  $("#ql-contact-preview").innerHTML = `
    <div class="dbg-pills">
      <span class="pill pill-purple">${esc(quickLinkCtx.platform)}</span>
      <strong>${esc(cleanName || "—")}</strong>
      ${senderId ? `<code>${esc(senderId)}</code>` : ""}
    </div>`;
  const sel = $("#ql-person-select");
  if (sel) {
    sel.innerHTML = '<option value="">— Wybierz osobę z Katalogu osób —</option>' +
      personsCache.map((p) => `<option value="${esc(p.person_id)}">${esc(p.display_name)} (${esc(p.relation)}${p.phone_number ? ` • ${esc(p.phone_number)}` : ""})</option>`).join("");
  }
  if ($("#ql-phone-input")) $("#ql-phone-input").value = detectedPhone;
  modal.classList.remove("hidden");
}

function closeQuickLinkModal() {
  quickLinkCtx = null;
  $("#quick-link-person-modal")?.classList.add("hidden");
}

async function submitQuickLinkModal() {
  if (!quickLinkCtx) return;
  const pid = $("#ql-person-select")?.value || "";
  if (!pid) {
    showToast("Wybierz osobę z listy albo kliknij „+ Utwórz nową osobę”", true);
    return;
  }
  const phone = ($("#ql-phone-input")?.value || "").trim();
  const r = await apiJson("/api/persons/link-contact", {
    method: "POST",
    body: JSON.stringify({
      person_id: pid,
      platform: quickLinkCtx.platform,
      contact_id: quickLinkCtx.senderId,
      contact_name: quickLinkCtx.senderName,
      phone,
      remap_messages: true,
    }),
  });
  closeQuickLinkModal();
  await loadPersonsDirectorySilent();
  showToast(`Przypisano do „${r.person.display_name}” (zmapowano ${r.remap?.mapped ?? 0} wiad.)`);
  await refreshActiveTab();
}

function _appMfMatch(actual, filter, opts) {
  if (window.AlfredListKit?.matchesMultiFilter) {
    return window.AlfredListKit.matchesMultiFilter(actual, filter, opts);
  }
  const f = String(filter ?? "").trim().toLowerCase();
  if (!f || f === "all") return true;
  return String(actual ?? "").trim().toLowerCase() === f;
}

function renderPersonsTable() {
  const q = ($("#persons-search")?.value || "").trim().toLowerCase();
  const relF = ($("#persons-relation-filter")?.value || "").trim().toLowerCase();
  const filtered = personsCache.filter((p) => {
    if (relF && !_appMfMatch(p.relation || "", relF)) return false;
    if (q) {
      const hay = [
        p.person_id, p.display_name, p.relation, p.notes, p.phone_number, p.signal_id,
        ...(p.phone_numbers || []), ...(p.whatsapp_ids || []),
        ...(p.messenger_ids || []), ...(p.messenger_names || []), ...(p.aliases || []),
      ].filter(Boolean).join(" ").toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
  if ($("#persons-filter-count")) {
    $("#persons-filter-count").textContent = filtered.length === personsCache.length
      ? `${personsCache.length} osób`
      : `${filtered.length} z ${personsCache.length} osób`;
  }

  const chipHtml = (pid, field, val, cls = "", prefix = "") =>
    `<span class="contact-chip ${cls}">${prefix ? `${prefix} ` : ""}<code>${esc(val)}</code><button type="button" class="contact-chip-x" data-unlink-pid="${esc(pid)}" data-unlink-field="${esc(field)}" data-unlink-val="${esc(val)}" title="Odepnij ${esc(val)}">×</button></span>`;

  const tbody = $("#persons-tbody");
  if (!tbody) return;
  tbody.innerHTML = filtered.length
    ? filtered.map((p) => {
        const isOwner = p.person_id === "przemek" || p.person_id === "marta";
        const phones = (p.phone_numbers || []).length
          ? p.phone_numbers.map((ph) => chipHtml(p.person_id, "phone", ph, "is-wa", "📱")).join("")
          : '<span class="muted-note">brak numeru</span>';
        const waPart = (p.whatsapp_ids || []).length
          ? `<div class="mt-4">${p.whatsapp_ids.map((x) => chipHtml(p.person_id, "whatsapp_id", x, "is-wa", "WA")).join("")}</div>`
          : "";
        const sigPart = p.signal_id && p.signal_id !== p.phone_number
          ? `<div class="muted-note mt-4">Signal: <code>${esc(p.signal_id)}</code></div>`
          : "";
        const fbIds = (p.messenger_ids || []).map((x) => chipHtml(p.person_id, "messenger_id", x, "is-fb", "FB ID")).join("");
        const fbNames = (p.messenger_names || []).map((x) => chipHtml(p.person_id, "messenger_name", x, "is-fb", "FB")).join("");
        const aliases = (p.aliases || []).length
          ? `<div class="mt-4">${p.aliases.map((a) => chipHtml(p.person_id, "alias", a, "", "alias")).join("")}</div>`
          : "";
        const mc = p.message_counts || {};
        const msgBtn = `<button type="button" class="pill ${mc.total > 0 ? "pill-ok" : "pill-muted"} pill-link" data-open-person-memory="${esc(p.person_id)}" title="Pokaż wiadomości i pamięć tej osoby w zakładce Pamięć">💬 ${mc.total || 0} wiad.</button>`;
        const msgBreakdown = (mc.total || 0) > 0
          ? `<div class="muted-note mt-4">WA:${mc.whatsapp || 0} • Msg:${mc.messenger || 0} • Sig:${mc.signal || 0}</div>`
          : "";
        const kgBtn = p.kg_entity_id
          ? `<button type="button" class="pill pill-purple pill-link" data-open-person-kg="${esc(p.person_id)}" title="Skocz do węzła „${esc(p.kg_entity_name || p.display_name)}” w Grafie Wiedzy">🕸️ KG</button>`
          : `<span class="pill pill-muted" title="Zapisz osobę z opcją synchronizacji KG">KG: brak</span>`;
        const vaCls = p.voice_access === "full" ? "pill-ok" : (p.voice_access === "basic" ? "pill-blue" : "pill-muted");
        const vpMeta = biometricsCache?.profiles_by_id?.[p.person_id] || null;
        const vpPill = vpMeta
          ? `<button type="button" class="pill pill-ok pill-link" data-vp-open="${esc(p.person_id)}" data-vp-name="${esc(p.display_name)}" title="Kliknij, aby dograć próbkę głosu lub usunąć wzór biometryczny">🧬 ${vpMeta.samples_count} prób.</button>`
          : `<button type="button" class="pill pill-muted pill-link" data-vp-open="${esc(p.person_id)}" data-vp-name="${esc(p.display_name)}" title="Brak wzoru głosu — kliknij, aby nagrać próbki biometryczne">⚪ Nagraj głos</button>`;
        return `<tr data-person-row="${esc(p.person_id)}">
          <td><strong class="pill-link" data-open-person-360="${esc(p.person_id)}" title="Otwórz zunifikowaną Kartę 360° tej osoby">${esc(p.display_name)}</strong> <code class="muted-note">${esc(p.person_id)}</code>
              <div class="mt-4"><span class="pill ${isOwner ? "pill-ok" : "pill-muted"}">${esc(p.relation)}</span>${p.notes ? ` <span class="muted-note">• ${esc(p.notes)}</span>` : ""}</div></td>
          <td><div class="btn-row"><span class="pill ${vaCls}">${esc(p.voice_access)}</span>${vpPill}</div><div class="muted-note mt-4">${esc(p.address_form)} (${esc(p.grammatical_gender)})${p.notify_service ? ` • 🔔 ${esc(p.notify_service)}` : ""}</div></td>
          <td>${phones}${sigPart}${waPart}</td>
          <td>${fbIds || fbNames ? `${fbIds}${fbNames}` : '<span class="muted-note">niezmapowane</span>'}${aliases}</td>
          <td><div class="btn-row">${msgBtn}${kgBtn}</div>${msgBreakdown}</td>
          <td><div class="btn-row">
            <button type="button" class="btn btn-primary btn-sm" data-open-person-360="${esc(p.person_id)}" title="Zunifikowana Karta 360° (Profil, Oś czasu, Sentyment, Biometria, KG)">🪪 360°</button>
            <button type="button" class="btn btn-secondary btn-sm" data-open-timeline-person="${esc(p.person_id)}" data-open-timeline-name="${esc(p.display_name)}" title="Chronologiczna oś czasu tej osoby (L1/L2/L3/Czaty/KG)">🕒 Oś czasu</button>
            <button type="button" class="btn btn-secondary btn-sm" data-vp-open="${esc(p.person_id)}" data-vp-name="${esc(p.display_name)}" title="Nagraj / zarządzaj biometrią głosu tej osoby">🧬 Głos</button>
            <button type="button" class="btn btn-secondary btn-sm" data-person-edit="${esc(p.person_id)}" title="Edytuj profil osoby">✏️ Edytuj</button>
            <button type="button" class="btn btn-secondary btn-sm" data-person-merge="${esc(p.person_id)}" title="${isOwner ? "Scal inny duplikat DO tego domownika" : "Scal ten kontakt z inną osobą w katalogu"}">🔀</button>
            <button type="button" class="btn btn-secondary btn-sm" data-chat-as-person="${esc(p.person_id)}" title="Testuj czat Alfreda jako ta osoba">💬</button>
            ${!isOwner ? `<button type="button" class="btn btn-danger btn-sm" data-person-del="${esc(p.person_id)}" data-person-name="${esc(p.display_name)}" title="Usuń z katalogu">🗑️</button>` : ""}
          </div></td>
        </tr>`;
      }).join("")
    : '<tr><td colspan="6" class="muted-note">Brak osób pasujących do filtra.</td></tr>';
}

async function loadPersonsTab({ loadDiscovery = null, skipBiometrics = false } = {}) {
  const wantDiscovery = loadDiscovery === null ? (activeSubtabs.persons === "discovery") : !!loadDiscovery;
  const jobs = [apiJson("/api/persons")];
  if (!skipBiometrics) jobs.push(loadBiometricsStatus({ silent: true }));
  const [data] = await Promise.all(jobs);
  personsCache = data.persons || [];
  syncPersonSelectorsAcrossUI();
  const s = data.summary || {};

  const pills = $("#persons-summary-pills");
  if (pills) {
    pills.innerHTML = [
      `<span class="pill pill-blue">👥 Osób: ${s.total ?? personsCache.length}</span>`,
      `<span class="pill ${biometricsCache?.enrolled_count ? "pill-ok" : "pill-warn"}">🧬 Wzorców głosu: ${biometricsCache?.enrolled_count ?? 0}</span>`,
      `<span class="pill pill-ok">📱 Z numerem tel. (WA/Signal): ${s.with_phone ?? 0}</span>`,
      `<span class="pill pill-purple">💙 Zmapowane na Messenger: ${s.with_messenger ?? 0}</span>`,
      `<span class="pill pill-muted">💬 Zmapowane wiadomości: ${s.mapped_messages ?? 0}</span>`,
    ].join("");
  }

  renderPersonsTable();
  renderBiometricsCard();
  if (wantDiscovery) {
    await loadBridgeContactsDiscovery();
  }
}

// ---------------------------------------------------------------------------
// Local Voice Biometrics Management (CAM++_LM 512-dim, STRICT_LOCAL)
// ---------------------------------------------------------------------------

const VOICE_ENROLL_PHRASES = [
  "Hej Alfred, włącz światło w salonie i sprawdź jutrzejszą pogodę.",
  "Alfred, co mamy dzisiaj w kalendarzu i na liście zakupów?",
  "Cześć Alfred, sprawdzam rozpoznawanie mojego głosu w mieszkaniu.",
  "Alfred, ustaw temperaturę w biurze na dwadzieścia jeden stopni.",
];

async function loadBiometricsStatus({ silent = false } = {}) {
  try {
    const data = await apiJson("/api/audio/biometrics");
    biometricsCache = data;
    syncPersonSelectorsAcrossUI();
    updateChatContextSummary();
    renderBiometricsCard();
    if (activeTab === "persons") {
      renderPersonsTable();
    }
    if (activeTab === "persons") {
      renderBiometricsHub();
    }
    return data;
  } catch (err) {
    if (!silent) showToast(`Błąd biometrii: ${err.message}`, true);
    return null;
  }
}

function renderBiometricsCard() {
  const st = biometricsCache;
  const pPill = $("#persons-bio-pill");
  if (pPill && st) {
    const ss = st.storage_summary || {};
    const clCnt = Number(st.unknown_clusters_count ?? ss.unknown_clusters ?? 0);
    pPill.textContent = st.available
      ? `🧬 ${st.enrolled_count ?? 0} wzorców • ${ss.wav_samples ?? 0} WAV${clCnt > 0 ? ` • 🔍 ${clCnt} Osoba#` : ""} • ${ss.unassigned_inbox_clips ?? 0} do przypisania`
      : "❌ Model niedostępny";
    pPill.className = `pill ${st.enrolled_count ? "pill-ok" : "pill-warn"}`;
  }
  const pillsEl = $("#bio-status-pills");
  if (!pillsEl || !st) return;
  const ss = st.storage_summary || {};
  const clCnt = Number(st.unknown_clusters_count ?? ss.unknown_clusters ?? 0);
  const clWavs = Number(ss.cluster_wav_samples ?? 0);
  const enrolledPills = (st.profiles || []).map(
    (p) => `<span class="pill pill-ok">🧬 ${esc(p.display_name || p.person_id)} (${p.samples_count} prób.)</span>`
  );
  pillsEl.innerHTML = [
    `<span class="pill ${st.available ? "pill-ok" : "pill-err"}">${st.available ? `✅ Model: ${esc(st.model)}` : "❌ Model niedostępny"}</span>`,
    `<span class="pill pill-blue">👥 Wzorce: ${st.enrolled_count ?? 0}</span>`,
    `<span class="pill ${clCnt > 0 ? "pill-warn" : "pill-muted"}">🔍 Nieznani (Osoba#): ${clCnt} (${clWavs} WAV)</span>`,
    `<span class="pill pill-purple">🎵 Próbki WAV: ${ss.wav_samples ?? 0} (${fmtBytesShort(ss.size_bytes)})</span>`,
    `<span class="pill ${(ss.unassigned_inbox_clips || 0) > 0 ? "pill-warn" : "pill-muted"}">📥 Post factum: ${ss.unassigned_inbox_clips ?? 0} nieprzypisanych / ${ss.inbox_clips ?? 0}</span>`,
    ...enrolledPills,
  ].join("");

  const clBadge = $("#bio-clusters-badge");
  if (clBadge) {
    clBadge.textContent = String(clCnt);
    clBadge.className = `pill ${clCnt > 0 ? "pill-warn" : "pill-muted"}`;
  }

  const badge = $("#bio-inbox-badge");
  if (badge) {
    const u = ss.unassigned_inbox_clips ?? 0;
    badge.textContent = String(u);
    badge.className = `pill ${u > 0 ? "pill-warn" : "pill-muted"}`;
  }

  const thRange = $("#bio-thresh-range");
  const thVal = $("#bio-thresh-val");
  const mgRange = $("#bio-margin-range");
  const mgVal = $("#bio-margin-val");
  const clRange = $("#bio-cluster-thresh-range");
  const clVal = $("#bio-cluster-thresh-val");
  if (thRange && thVal && st.threshold != null) {
    thRange.value = Number(st.threshold).toFixed(2);
    thVal.textContent = Number(st.threshold).toFixed(2);
  }
  if (mgRange && mgVal && st.min_margin != null) {
    mgRange.value = Number(st.min_margin).toFixed(2);
    mgVal.textContent = Number(st.min_margin).toFixed(2);
  }
  if (clRange && clVal && st.cluster_threshold != null) {
    clRange.value = Number(st.cluster_threshold).toFixed(2);
    clVal.textContent = Number(st.cluster_threshold).toFixed(2);
  }
}

function switchBioSubtab(sub, { syncHash = true } = {}) {
  const bioMap = {
    profiles: "voiceprints",
    voiceprints: "voiceprints",
    clusters: "clusters",
    inbox: "clusters",
    l1: "clusters",
    matrix: "quality",
    quality: "quality",
  };
  const mapped = bioMap[sub] || "voiceprints";
  bioActiveSubtab = sub || "profiles";
  if (activeTab !== "persons") {
    switchTab("persons", mapped);
  } else {
    switchSectionSubtab("persons", mapped, { syncHash });
  }
}

function _personSelectOptionsHtml({ excludeId = "", placeholder = "" } = {}) {
  const list = (personsCache && personsCache.length)
    ? personsCache
    : [
        { person_id: "przemek", display_name: "Przemek", relation: "domownik" },
        { person_id: "marta", display_name: "Marta", relation: "domownik" },
        { person_id: "romek", display_name: "Romek", relation: "dziecko" },
      ];
  const opts = [];
  if (placeholder) opts.push(`<option value="">${esc(placeholder)}</option>`);
  for (const p of list) {
    if (excludeId && p.person_id === excludeId) continue;
    opts.push(`<option value="${esc(p.person_id)}">${esc(p.display_name)} (${esc(p.relation || p.person_id)})</option>`);
  }
  return opts.join("");
}

async function loadBiometricsTab({ skipPersons = false } = {}) {
  const jobs = [
    skipPersons ? Promise.resolve(null) : apiJson("/api/persons").catch(() => null),
    loadBiometricsStatus({ silent: true }),
    loadBiometricsInbox({ silent: true }),
  ];
  const [pData] = await Promise.all(jobs);
  if (pData && Array.isArray(pData.persons)) {
    personsCache = pData.persons;
    syncPersonSelectorsAcrossUI();
  }
  renderBiometricsCard();
  renderBiometricsHub();
  if (bioActiveSubtab === "l1") {
    await loadBiometricsL1Attribution();
  }
}

function renderBiometricsHub() {
  const quickSel = $("#bio-quick-person");
  if (quickSel) {
    const prev = quickSel.value;
    quickSel.innerHTML = _personSelectOptionsHtml();
    if (prev && Array.from(quickSel.options).some((o) => o.value === prev)) quickSel.value = prev;
  }
  const fSel = $("#bio-samples-person-filter");
  if (fSel) {
    const prevF = fSel.value;
    fSel.innerHTML = `<option value="">Wszystkie osoby</option>` + _personSelectOptionsHtml();
    if (prevF && Array.from(fSel.options).some((o) => o.value === prevF)) fSel.value = prevF;
  }
  const l1Target = $("#bio-l1-target-person");
  if (l1Target) {
    const prevT = l1Target.value;
    l1Target.innerHTML = _personSelectOptionsHtml();
    if (prevT && Array.from(l1Target.options).some((o) => o.value === prevT)) l1Target.value = prevT;
  }
  const l1Filter = $("#bio-l1-speaker-filter");
  if (l1Filter) {
    const prevLF = l1Filter.value || "unknown";
    const clOpts = (biometricsCache?.unknown_clusters || [])
      .map((c) => `<option value="${esc(c.cluster_id)}">🔍 ${esc(c.display_name || formatClusterLabel(c.cluster_id))} (${c.utterance_count || 1} wyp.)</option>`)
      .join("");
    l1Filter.innerHTML =
      `<option value="unknown">❓ Wszystkie nieprzypisane (unknown + Osoba#)</option>` +
      `<option value="clusters">🔍 Tylko klastry nieznanych mówców (Osoba#)</option>` +
      `<option value="all">🌐 Wszyscy mówcy</option>` +
      clOpts +
      _personSelectOptionsHtml();
    if (Array.from(l1Filter.options).some((o) => o.value === prevLF)) l1Filter.value = prevLF;
  }
  renderBiometricsProfilesGrid();
  renderBiometricsSamplesTable();
  renderBiometricsClusters();
}

function renderBiometricsClusters() {
  const wrap = $("#bio-clusters-list");
  if (!wrap) return;
  const clusters = biometricsCache?.unknown_clusters || [];
  if (!clusters.length) {
    wrap.innerHTML = '<div class="muted-note">Brak wykrytych nieznanych mówców. Gdy ktokolwiek bez wzorca głosu odezwie się przy włączonym nasłuchu (domowym lub w Czacie), Alfred automatycznie utworzy profil <strong>Osoba#1</strong>, <strong>Osoba#2</strong>, … i zbierze pasywne próbki głosu do późniejszego przypisania wstecz.</div>';
    return;
  }
  wrap.innerHTML = clusters.map((c) => {
    const cid = c.cluster_id;
    const disp = c.display_name || formatClusterLabel(cid);
    const col = speakerAccentColor(cid);
    const samples = c.samples || [];
    const samplesHtml = samples.length
      ? samples.map((sp) => {
          const playUrl = `/api/audio/biometrics/clusters/sample?cluster_id=${encodeURIComponent(cid)}&sample_id=${encodeURIComponent(sp.sample_id)}`;
          const dlUrl = `${playUrl}&download=1`;
          const durSec = ((sp.duration_ms || 0) / 1000).toFixed(1);
          const quote = sp.text ? ` <span class="muted-note">„${esc(sp.text.slice(0, 80))}${sp.text.length > 80 ? "…" : ""}”</span>` : "";
          return `<div class="bio-cluster-sample-row">
            <span><strong>${durSec} s</strong>${sp.zone ? ` • ${esc(sp.zone)}` : ""} • ${esc(fmtTime(sp.created_at))}${quote}</span>
            <span class="btn-row">
              <button type="button" class="btn btn-secondary btn-xs" data-vp-play-url="${esc(playUrl)}">▶️</button>
              <a class="btn btn-secondary btn-xs" href="${esc(dlUrl)}" download title="Pobierz WAV">⬇️</a>
            </span>
          </div>`;
        }).join("")
      : '<div class="muted-note">Brak zapisanych plików WAV (zapisany sam wektor głosu).</div>';

    const mergeOptions = clusters
      .filter((o) => o.cluster_id !== cid)
      .map((o) => `<option value="${esc(o.cluster_id)}">🔍 ${esc(o.display_name || formatClusterLabel(o.cluster_id))} (${o.utterance_count || 1} wyp.)</option>`)
      .join("");
    const mergeRow = mergeOptions
      ? `<div class="inline-controls mt-4">
          <select class="select-sm" style="flex:1;font-size:11.5px" data-bio-cl-merge-sel="${esc(cid)}">
            <option value="">🔀 Scal z innym nieznanym mówcą…</option>
            ${mergeOptions}
          </select>
          <button type="button" class="btn btn-secondary btn-xs" data-bio-cl-merge-btn="${esc(cid)}">Scal</button>
        </div>`
      : "";

    return `<div class="bio-cluster-card" data-cluster-id="${esc(cid)}" style="--cl-accent:${col}">
      <div class="card-header">
        <div>
          <span class="tr-speaker-dot" style="display:inline-block;background:${col};margin-right:6px"></span>
          <strong>${esc(disp)}</strong> <code class="muted-note">${esc(cid)}</code>
          <div class="muted-note mt-4">
            ${c.utterance_count || 1} wypowiedzi • ${c.embedding_count || 1} wekt. • ${samples.length} WAV (${fmtBytesShort(c.size_bytes || 0)})
            ${c.last_zone ? ` • @ ${esc(c.last_zone)}` : ""}
          </div>
        </div>
        <div class="btn-row">
          <span class="pill pill-warn">🔒 voice_access: none</span>
          <button type="button" class="btn btn-danger btn-xs" data-bio-cl-del="${esc(cid)}" data-bio-cl-name="${esc(disp)}" title="Usuń klaster i jego próbki WAV (np. głos z TV)">🗑️</button>
        </div>
      </div>
      ${c.last_text ? `<div class="bio-cluster-quote">„${esc(c.last_text)}”</div>` : ""}
      <div class="muted-note" style="font-size:11px">Pierwszy raz: ${esc(fmtTime(c.first_seen_at))} • Ostatnio: ${esc(fmtTime(c.last_seen_at))}</div>
      <div class="bio-cluster-samples">${samplesHtml}</div>
      <div class="bio-cluster-promote-box">
        <div class="inline-controls" style="flex-wrap:wrap;gap:6px">
          <select class="select-sm" style="flex:1;min-width:170px" data-bio-cl-person-sel="${esc(cid)}">
            ${_personSelectOptionsHtml({ placeholder: "Wybierz osobę z Katalogu…" })}
            <option value="__new__">➕ Utwórz nową osobę w Katalogu…</option>
          </select>
          <button type="button" class="btn btn-primary btn-xs" data-bio-cl-promote="${esc(cid)}">✅ Przypisz wstecz</button>
        </div>
        <div class="inline-controls mt-4 hidden" data-bio-cl-new-box="${esc(cid)}" style="flex-wrap:wrap;gap:6px">
          <input type="text" class="select-sm" style="flex:1;min-width:130px" placeholder="Imię / nazwa nowej osoby…" data-bio-cl-new-name="${esc(cid)}" />
          <input type="text" class="select-sm" style="width:120px" value="znajomy" placeholder="Relacja (np. babcia)" data-bio-cl-new-rel="${esc(cid)}" />
        </div>
        <div class="inline-controls mt-4" style="flex-wrap:wrap;gap:10px">
          <label class="chk" style="font-size:11.5px"><input type="checkbox" data-bio-cl-add-wavs="${esc(cid)}" checked /> 🧬 Utwórz / uzupełnij wzorzec głosu</label>
          <label class="chk" style="font-size:11.5px"><input type="checkbox" data-bio-cl-retro="${esc(cid)}" checked /> 🔄 Zaktualizuj wstecz (L1/L2/L3/KG/Redis)</label>
        </div>
      </div>
      ${mergeRow}
    </div>`;
  }).join("");
}

function renderBiometricsProfilesGrid() {
  const grid = $("#bio-profiles-grid");
  if (!grid) return;
  const byId = biometricsCache?.profiles_by_id || {};
  const knownMap = new Map();
  for (const p of (personsCache || [])) knownMap.set(p.person_id, p);
  for (const bp of (biometricsCache?.profiles || [])) {
    if (!knownMap.has(bp.person_id)) {
      knownMap.set(bp.person_id, {
        person_id: bp.person_id,
        display_name: bp.display_name || bp.person_id,
        relation: "spoza katalogu",
        voice_access: bp.voice_access || "none",
      });
    }
  }
  const all = Array.from(knownMap.values()).sort((a, b) => {
    const ea = byId[a.person_id] ? 1 : 0;
    const eb = byId[b.person_id] ? 1 : 0;
    if (ea !== eb) return eb - ea;
    const fa = a.voice_access === "full" ? 1 : 0;
    const fb = b.voice_access === "full" ? 1 : 0;
    if (fa !== fb) return fb - fa;
    return String(a.display_name).localeCompare(String(b.display_name), "pl");
  });
  if (!all.length) {
    grid.innerHTML = '<div class="muted-note">Brak osób w katalogu.</div>';
    return;
  }
  grid.innerHTML = all.map((p) => {
    const bp = byId[p.person_id] || null;
    const wavCnt = (bp?.samples || []).length;
    const accessPill = p.voice_access === "full"
      ? '<span class="pill pill-ok">pełny dostęp</span>'
      : (p.voice_access === "basic" ? '<span class="pill pill-blue">podstawowy</span>' : '<span class="pill pill-muted">tylko pasywna</span>');
    const statusPill = bp
      ? `<span class="pill pill-ok">✅ ${bp.samples_count} prób. (${wavCnt} WAV)</span>`
      : '<span class="pill pill-muted">⚪ brak wzorca</span>';
    const moveHtml = bp
      ? `<div class="inline-controls mt-4">
          <select class="select-sm" data-bio-move-prof-sel="${esc(p.person_id)}" style="flex:1;font-size:11.5px">
            ${_personSelectOptionsHtml({ excludeId: p.person_id, placeholder: "🔀 Przenieś / scal wzorzec do…" })}
          </select>
          <button type="button" class="btn btn-secondary btn-xs" data-bio-move-prof-btn="${esc(p.person_id)}">Przenieś</button>
        </div>`
      : "";
    return `<div class="bio-profile-card ${bp ? "enrolled" : ""}">
      <div class="card-header">
        <div>
          <strong>${esc(p.display_name)}</strong> <code class="muted-note">${esc(p.person_id)}</code>
          <div class="muted-note">${esc(p.relation || "")} ${accessPill}</div>
        </div>
        ${statusPill}
      </div>
      <div class="muted-note">${bp ? `Wektor: ${bp.dim || 512}-dim • aktualizacja: ${esc(fmtTime(bp.updated_at))}` : "Nagraj lub wgraj 2–3 krótkie próbki głosu (2–5 s)."}</div>
      <div class="btn-row">
        <button type="button" class="btn ${bp ? "btn-secondary" : "btn-primary"} btn-xs" data-vp-open="${esc(p.person_id)}" data-vp-name="${esc(p.display_name)}">🎙️ ${bp ? "Próbki / +Dodaj" : "Nagraj głos"}</button>
        ${bp ? `<button type="button" class="btn btn-danger btn-xs" data-bio-del-prof="${esc(p.person_id)}" data-bio-del-name="${esc(p.display_name)}">🗑️ Usuń wzorzec</button>` : ""}
      </div>
      ${moveHtml}
    </div>`;
  }).join("");
}

function renderBiometricsSamplesTable() {
  const tbody = $("#bio-samples-tbody");
  if (!tbody) return;
  const fPerson = ($("#bio-samples-person-filter")?.value || "").trim().toLowerCase();
  const q = ($("#bio-samples-search")?.value || "").trim().toLowerCase();
  const rows = [];
  for (const prof of (biometricsCache?.profiles || [])) {
    if (fPerson && !_appMfMatch(prof.person_id || "", fPerson)) continue;
    for (const sp of (prof.samples || [])) {
      const hay = `${prof.person_id} ${prof.display_name || ""} ${sp.sample_id} ${sp.label || ""} ${sp.source || ""}`.toLowerCase();
      if (q && !hay.includes(q)) continue;
      rows.push({ prof, sp });
    }
  }
  rows.sort((a, b) => String(b.sp.created_at || "").localeCompare(String(a.sp.created_at || "")));
  const cntPill = $("#bio-samples-count-pill");
  if (cntPill) cntPill.textContent = `${rows.length} próbek`;
  if (!rows.length) {
    tbody.innerHTML = '<tr><td colspan="6" class="muted-note">Brak zapisanych próbek WAV pasujących do filtra.</td></tr>';
    return;
  }
  const srcLabel = (s) => (s === "upload" ? "📁 plik" : (s === "continuous" ? "🏠 nasłuch" : (s === "post_factum" ? "📥 post factum" : (s === "passive_cluster" ? "🔍 z Osoba#" : "🎙️ mikrofon"))));
  tbody.innerHTML = rows.map(({ prof, sp }) => {
    const pid = prof.person_id;
    const pidQ = encodeURIComponent(pid);
    const sidQ = encodeURIComponent(sp.sample_id);
    const playUrl = `/api/audio/biometrics/sample?person_id=${pidQ}&sample_id=${sidQ}`;
    const dlUrl = `${playUrl}&download=1`;
    const durSec = ((sp.duration_ms || 0) / 1000).toFixed(1);
    const kb = Math.max(1, Math.round((sp.size_bytes || 0) / 1024));
    return `<tr>
      <td><strong>${esc(prof.display_name || pid)}</strong><div class="muted-note"><code>${esc(pid)}</code></div></td>
      <td>
        <span class="pill pill-muted">${srcLabel(sp.source)}</span> <strong>${durSec} s</strong> (${kb} KB)
        <div class="muted-note">${esc(fmtTime(sp.created_at))}</div>
      </td>
      <td>
        <div class="inline-controls">
          <input type="text" class="select-sm" style="min-width:140px;max-width:220px" value="${esc(sp.label || "")}" placeholder="Opis próbki…" data-bio-lbl-input="${esc(pid)}:${esc(sp.sample_id)}" />
          <button type="button" class="btn btn-secondary btn-xs" data-bio-lbl-save-pid="${esc(pid)}" data-bio-lbl-save-sid="${esc(sp.sample_id)}" title="Zapisz opis próbki">💾</button>
        </div>
      </td>
      <td>
        <div class="btn-row">
          <button type="button" class="btn btn-secondary btn-xs" data-vp-play-url="${esc(playUrl)}">▶️ Odsłuchaj</button>
          <a class="btn btn-secondary btn-xs" href="${esc(dlUrl)}" download>⬇️ WAV</a>
        </div>
      </td>
      <td>
        <div class="inline-controls">
          <select class="select-sm" style="font-size:11.5px;max-width:155px" data-bio-move-sample-sel="${esc(pid)}:${esc(sp.sample_id)}">
            ${_personSelectOptionsHtml({ excludeId: pid, placeholder: "Przenieś do…" })}
          </select>
          <button type="button" class="btn btn-secondary btn-xs" data-bio-move-sample-pid="${esc(pid)}" data-bio-move-sample-sid="${esc(sp.sample_id)}">🔀</button>
        </div>
      </td>
      <td>
        <button type="button" class="btn btn-danger btn-xs" data-bio-del-sample-pid="${esc(pid)}" data-bio-del-sample-sid="${esc(sp.sample_id)}" title="Usuń próbkę i przelicz wzorzec">🗑️</button>
      </td>
    </tr>`;
  }).join("");
}

async function loadBiometricsInbox({ silent = false } = {}) {
  try {
    const showRec = !!$("#bio-inbox-show-recognized")?.checked;
    const showAsg = !!$("#bio-inbox-show-assigned")?.checked;
    const data = await apiJson(
      `/api/audio/biometrics/inbox?include_recognized=${showRec ? 1 : 0}&include_assigned=${showAsg ? 1 : 0}&limit=40`
    );
    bioInboxCache = data.clips || [];
    renderBiometricsInbox();
    const unassigned = bioInboxCache.filter((c) => !c.assigned_person_id && !c.confident).length;
    const badge = $("#bio-inbox-badge");
    if (badge) {
      badge.textContent = String(unassigned);
      badge.className = `pill ${unassigned > 0 ? "pill-warn" : "pill-muted"}`;
    }
    return bioInboxCache;
  } catch (err) {
    if (!silent) showToast(`Błąd kolejki post factum: ${err.message}`, true);
    return [];
  }
}

function renderBiometricsInbox() {
  const wrap = $("#bio-inbox-list");
  if (!wrap) return;
  const showRec = !!$("#bio-inbox-show-recognized")?.checked;
  const showAsg = !!$("#bio-inbox-show-assigned")?.checked;
  if (!bioInboxCache.length) {
    wrap.innerHTML = (!showRec && !showAsg)
      ? '<div class="muted-note">✅ Brak nieprzypisanych nagrań — wszystkie ostatnie wypowiedzi zostały rozpoznane lub przypisane. Zaznacz „Pokaż rozpoznane” lub „Pokaż przypisane”, aby podejrzeć historię ostatnich 30 klipów.</div>'
      : '<div class="muted-note">Brak nagrań spełniających wybrane filtry w kolejce post factum.</div>';
    return;
  }
  const srcLbl = (s) => (s === "continuous" ? "🏠 Nasłuch" : (s === "verify" ? "🧪 Test" : "🎙️ Czat"));
  wrap.innerHTML = bioInboxCache.map((c) => {
    const cid = c.clip_id;
    const playUrl = `/api/audio/biometrics/inbox/audio?clip_id=${encodeURIComponent(cid)}`;
    const dlUrl = `${playUrl}&download=1`;
    const durSec = ((c.duration_ms || 0) / 1000).toFixed(1);
    const scorePct = Math.round(Number(c.score || 0) * 100);
    const assigned = !!c.assigned_person_id;
    const detPill = c.confident
      ? `<span class="pill pill-ok">🧬 Wykryto: ${esc(c.detected_name)} (${scorePct}%)</span>`
      : `<span class="pill pill-warn">❓ ${esc(c.detected_name || "Nieznany głos")} (${scorePct}% • ${esc(c.reason || "brak dopasowania")})</span>`;
    const assignPill = assigned
      ? `<span class="pill pill-ok">✅ Przypisano → ${esc(c.assigned_display_name || c.assigned_person_id)}</span>`
      : (c.confident
        ? '<span class="pill pill-ok">✅ Rozpoznano automatycznie</span>'
        : '<span class="pill pill-muted">Oczekuje na przypisanie</span>');
    const l1Pill = c.l1_utterance_id != null ? `<span class="pill pill-blue">L1 #${c.l1_utterance_id}</span>` : "";
    return `<div class="bio-inbox-item ${(assigned || c.confident) ? "is-assigned" : "is-unassigned"}">
      <div class="card-header">
        <div class="dbg-pills">
          <span class="pill pill-muted">${srcLbl(c.source)} • ${esc(c.zone || "biuro")}</span>
          <span><strong>${durSec} s</strong> • ${esc(fmtTime(c.created_at))}</span>
          ${detPill}
          ${l1Pill}
          ${assignPill}
        </div>
        <div class="btn-row">
          <button type="button" class="btn btn-secondary btn-xs" data-vp-play-url="${esc(playUrl)}">▶️ Odsłuchaj</button>
          <a class="btn btn-secondary btn-xs" href="${esc(dlUrl)}" download>⬇️ WAV</a>
          <button type="button" class="btn btn-danger btn-xs" data-bio-inbox-del="${esc(cid)}" title="Odrzuć / usuń z kolejki">🗑️</button>
        </div>
      </div>
      ${c.text ? `<div class="muted-note" style="color:var(--text)">„${esc(c.text)}”</div>` : ""}
      <div class="inline-controls" style="flex-wrap:wrap;gap:8px">
        <select class="select-sm" style="max-width:210px" data-bio-inbox-person="${esc(cid)}">
          ${_personSelectOptionsHtml({ placeholder: "Wybierz kontakt z katalogu…" })}
        </select>
        <label class="chk" style="font-size:11.5px"><input type="checkbox" data-bio-inbox-enroll="${esc(cid)}" checked /> 🧬 Dodaj jako próbkę głosu</label>
        ${c.l1_utterance_id != null ? `<label class="chk" style="font-size:11.5px"><input type="checkbox" data-bio-inbox-l1="${esc(cid)}" checked /> 📝 Popraw mówcę w L1 #${c.l1_utterance_id}</label>` : ""}
        <button type="button" class="btn btn-primary btn-xs" data-bio-inbox-assign="${esc(cid)}">✅ Przypisz post factum</button>
      </div>
    </div>`;
  }).join("");
}

async function loadBiometricsL1Attribution() {
  const sp = $("#bio-l1-speaker-filter")?.value || "unknown";
  const q = ($("#bio-l1-search")?.value || "").trim();
  const dateFrom = ($("#bio-l1-date-from")?.value || "").trim();
  const dateTo = ($("#bio-l1-date-to")?.value || "").trim();
  const data = await apiJson(`/api/audio/biometrics/unattributed-l1?speaker=${encodeURIComponent(sp)}&q=${encodeURIComponent(q)}&date_from=${encodeURIComponent(dateFrom)}&date_to=${encodeURIComponent(dateTo)}&limit=80`);
  bioL1Cache = data.rows || [];
  renderBiometricsL1Table();
}

function updateBioL1BatchButton() {
  const n = $$(".bio-l1-chk:checked").length;
  const btn = $("#btn-bio-l1-batch-assign");
  if (btn) {
    btn.disabled = n === 0;
    btn.textContent = n > 0 ? `✅ Przypisz zaznaczone (${n})` : "✅ Przypisz zaznaczone";
  }
  const delBtn = $("#btn-bio-l1-batch-del");
  if (delBtn) {
    delBtn.disabled = n === 0;
    delBtn.textContent = n > 0 ? `🗑️ Usuń zaznaczone (${n})` : "🗑️ Usuń zaznaczone";
  }
}

function renderBiometricsL1Table() {
  const tbody = $("#bio-l1-tbody");
  if (!tbody) return;
  const pill = $("#bio-l1-count-pill");
  if (pill) pill.textContent = `${bioL1Cache.length} wypowiedzi`;
  if ($("#bio-l1-chk-all")) $("#bio-l1-chk-all").checked = false;
  updateBioL1BatchButton();
  if (!bioL1Cache.length) {
    tbody.innerHTML = '<tr><td colspan="5" class="muted-note">Brak wypowiedzi L1 pasujących do filtra.</td></tr>';
    return;
  }
  const optsHtml = _personSelectOptionsHtml({ placeholder: "Przypisz do…" });
  tbody.innerHTML = bioL1Cache.map((r) => `<tr>
    <td><input type="checkbox" class="bio-l1-chk" value="${r.utterance_id}" /></td>
    <td><div>${esc(fmtTime(r.ts))}</div><div class="muted-note">${esc(r.zone)} • #${r.utterance_id}</div></td>
    <td>${isUnknownClusterId(r.speaker) ? personLinkPillHtml(r.speaker) : `<span class="pill ${["unknown", "guest", "gosc", ""].includes(String(r.speaker || "").toLowerCase()) ? "pill-warn" : "pill-blue"}">${esc(r.speaker_display_name || r.speaker || "unknown")}</span>`}</td>
    <td>${esc(r.text || "")}</td>
    <td>
      <div class="inline-controls">
        <select class="select-sm" style="max-width:165px;font-size:11.5px" data-bio-l1-row-sel="${r.utterance_id}">${optsHtml}</select>
        <button type="button" class="btn btn-primary btn-xs" data-bio-l1-row-btn="${r.utterance_id}">✅</button>
      </div>
    </td>
  </tr>`).join("");
}

function renderBiometricsVerifyResult(r) {
  const box = $("#bio-verify-box");
  if (!box) return;
  const pct = Math.round(Number(r.score || 0) * 100);
  const thPct = Math.round(Number(r.threshold || 0.58) * 100);
  const rows = Object.entries(r.scores || {})
    .sort((a, b) => Number(b[1]) - Number(a[1]))
    .map(([pid, sc]) => {
      const pPct = Math.max(0, Math.min(100, Math.round(Number(sc) * 100)));
      const isWin = r.confident && pid === r.detected_speaker;
      const prof = findPersonInCache(pid);
      const lbl = prof ? prof.display_name : pid;
      return `<div class="bio-score-row">
        <strong>${esc(lbl)}</strong>
        <div class="bio-score-bar"><div class="bio-score-fill ${isWin ? "is-match" : ""}" style="width:${pPct}%"></div></div>
        <span>${pPct}%</span>
      </div>`;
    }).join("");
  const clRows = Object.entries(r.cluster_scores || {})
    .sort((a, b) => Number(b[1]) - Number(a[1]))
    .map(([cid, sc]) => {
      const pPct = Math.max(0, Math.min(100, Math.round(Number(sc) * 100)));
      const isWin = r.is_unknown_cluster && cid === r.detected_speaker;
      return `<div class="bio-score-row">
        <strong>🔍 ${esc(formatClusterLabel(cid))}</strong>
        <div class="bio-score-bar"><div class="bio-score-fill ${isWin ? "is-match" : ""}" style="width:${pPct}%"></div></div>
        <span>${pPct}%</span>
      </div>`;
    }).join("");
  const head = r.confident
    ? `<div class="alert alert-ok">✅ Rozpoznano: <strong>${esc(r.detected_name)}</strong> (${pct}% ≥ próg ${thPct}% • ${r.latency_ms} ms)</div>`
    : (r.is_unknown_cluster
      ? `<div class="alert alert-warn">🔍 Dopasowano do nieznanego mówcy: <strong>${esc(r.detected_name)}</strong> (${pct}% • ${r.cluster_samples || 0} próbek pasywnych • ${r.latency_ms} ms) — możesz przypisać go w zakładce <strong>🔍 Nieznani mówcy</strong></div>`
      : `<div class="alert alert-warn">⚠️ Wynik: <strong>${esc(r.detected_name || "Nieznany głos")}</strong> (${pct}%, powód: <code>${esc(r.reason)}</code> • ${r.latency_ms} ms) — klip trafił też do zakładki <strong>📥 Post factum</strong></div>`);
  box.innerHTML = `${head}${(rows || clRows) ? `<div class="bio-score-list">${rows}${clRows}</div>` : ""}`;
}

async function runBiometricsVerifyFile(file) {
  if (!file) return;
  const box = $("#bio-verify-box");
  if (box) box.innerHTML = `<div class="muted-note">🧬 Analizuję plik „${esc(file.name)}” (dekodowanie + wektor CAM++_LM)…</div>`;
  try {
    const b64 = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const s = String(reader.result || "");
        const idx = s.indexOf(",");
        resolve(idx >= 0 ? s.slice(idx + 1) : s);
      };
      reader.onerror = () => reject(new Error("Nie udało się odczytać pliku"));
      reader.readAsDataURL(file);
    });
    const r = await apiJson("/api/audio/biometrics/verify", {
      method: "POST",
      body: JSON.stringify({ audio_b64: b64 }),
    });
    renderBiometricsVerifyResult(r);
    await loadBiometricsInbox({ silent: true });
  } catch (err) {
    if (box) box.innerHTML = `<div class="alert alert-err">❌ ${esc(err.message)}</div>`;
  }
}

function startManual16kWavRecorder({ maxMs = 6000, vuSelector = null, timerSelector = null, onStop }) {
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    showToast("Przeglądarka wymaga HTTPS (https://172.23.0.7:8444) do nagrywania głosu", true);
    return Promise.resolve(null);
  }
  if (homeListener.active) homeListener.stop();
  if (micRecorder && micRecorder.state === "recording") { micCancelled = true; micRecorder.stop(); }

  return navigator.mediaDevices.getUserMedia({
    audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
  }).then(async (stream) => {
    const AC = window.AudioContext || window.webkitAudioContext;
    const ac = new AC();
    if (ac.state === "suspended") await ac.resume().catch(() => {});
    const src = ac.createMediaStreamSource(stream);
    const hp = ac.createBiquadFilter();
    hp.type = "highpass";
    hp.frequency.value = 85;
    src.connect(hp);

    const chunks = [];
    let pos = 0;
    let tail = null;
    const ratio = ac.sampleRate / 16000;
    let stopped = false;

    const ingest = (samples) => {
      if (stopped) return;
      let sArr = samples;
      if (tail !== null) {
        const merged = new Float32Array(samples.length + 1);
        merged[0] = tail;
        merged.set(samples, 1);
        sArr = merged;
      }
      const out = [];
      while (pos + 1 < sArr.length) {
        const idx = Math.floor(pos);
        const frac = pos - idx;
        const v = Math.max(-1, Math.min(1, sArr[idx] + (sArr[idx + 1] - sArr[idx]) * frac));
        out.push(v < 0 ? Math.round(v * 32768) : Math.round(v * 32767));
        pos += ratio;
      }
      tail = sArr[sArr.length - 1];
      pos -= (sArr.length - 1);
      if (out.length) {
        const i16 = new Int16Array(out);
        chunks.push(i16);
        if (vuSelector) {
          let acc = 0;
          for (let i = 0; i < i16.length; i++) { const f = i16[i] / 32768; acc += f * f; }
          const rms = Math.sqrt(acc / i16.length);
          const el = $(vuSelector);
          if (el) el.style.width = `${Math.min(100, Math.max(3, Math.round(rms * 650)))}%`;
        }
      }
    };

    let workletNode = null;
    let workletUrl = null;
    let procNode = null;
    let usedWorklet = false;
    if (ac.audioWorklet && typeof AudioWorkletNode !== "undefined") {
      try {
        const code = `class VpProc extends AudioWorkletProcessor { process(inputs) { const i = inputs[0]; if (i && i[0] && i[0].length) this.port.postMessage(i[0].slice(0)); return true; } } registerProcessor("alfred-vp-proc", VpProc);`;
        workletUrl = URL.createObjectURL(new Blob([code], { type: "application/javascript" }));
        await ac.audioWorklet.addModule(workletUrl);
        workletNode = new AudioWorkletNode(ac, "alfred-vp-proc", { numberOfInputs: 1, numberOfOutputs: 0 });
        workletNode.port.onmessage = (ev) => { if (ev.data) ingest(ev.data); };
        hp.connect(workletNode);
        usedWorklet = true;
      } catch {
        usedWorklet = false;
      }
    }
    if (!usedWorklet) {
      procNode = ac.createScriptProcessor(2048, 1, 1);
      procNode.onaudioprocess = (ev) => ingest(ev.inputBuffer.getChannelData(0));
      const g = ac.createGain();
      g.gain.value = 0;
      hp.connect(procNode);
      procNode.connect(g);
      g.connect(ac.destination);
    }

    const t0 = Date.now();
    const tick = setInterval(() => {
      const elapsed = Date.now() - t0;
      if (timerSelector && $(timerSelector)) {
        $(timerSelector).textContent = `${(elapsed / 1000).toFixed(1)} s`;
      }
      if (elapsed >= maxMs) handle.stop(false);
    }, 100);

    const handle = {
      stop(cancelled = false) {
        if (stopped) return;
        stopped = true;
        clearInterval(tick);
        try { if (workletNode) workletNode.disconnect(); } catch {}
        try { if (procNode) procNode.disconnect(); } catch {}
        try { hp.disconnect(); src.disconnect(); } catch {}
        if (workletUrl) { try { URL.revokeObjectURL(workletUrl); } catch {} }
        try { ac.close(); } catch {}
        stream.getTracks().forEach((tr) => tr.stop());
        if (vuSelector && $(vuSelector)) $(vuSelector).style.width = "3%";
        if (timerSelector && $(timerSelector)) $(timerSelector).textContent = "";
        const wavB64 = cancelled || !chunks.length ? "" : encodePcm16MonoWavBase64(chunks, 16000);
        if (typeof onStop === "function") onStop(wavB64, cancelled);
      },
    };
    return handle;
  }).catch((err) => {
    showToast(`Brak dostępu do mikrofonu: ${err.message}`, true);
    return null;
  });
}

function openVoiceprintModal(personId, displayName) {
  const pid = String(personId || "").trim().toLowerCase();
  const prof = findPersonInCache(pid);
  const name = displayName || prof?.display_name || pid;
  vpModalState = { personId: pid, displayName: name, phraseIdx: 0 };
  $("#vp-modal-title").textContent = `🧬 Wzór głosu — ${name}`;
  $("#vp-phrase-text").textContent = `„${VOICE_ENROLL_PHRASES[0]}”`;
  $("#vp-feedback").innerHTML = "";
  refreshVoiceprintModalStatus();
  $("#voiceprint-modal").classList.remove("hidden");
}

function refreshVoiceprintModalStatus() {
  if (!vpModalState) return;
  const meta = biometricsCache?.profiles_by_id?.[vpModalState.personId] || null;
  const pills = $("#vp-status-pills");
  if (pills) {
    pills.innerHTML = meta
      ? `<span class="pill pill-ok">✅ Zarejestrowany wzór: ${meta.samples_count} prób. (${meta.dim}-dim)</span>` +
        (meta.samples_count < 3 ? `<span class="pill pill-blue">Zalecane: min. 3 próbki (jeszcze ${3 - meta.samples_count})</span>` : `<span class="pill pill-ok">Gotowy do trybu „Auto”</span>`)
      : `<span class="pill pill-warn">⚪ Brak wzoru głosu — nagraj lub wgraj pierwszą próbkę</span>`;
  }
  const listEl = $("#vp-samples-list");
  if (listEl) {
    const samples = meta?.samples || [];
    if (!samples.length) {
      listEl.innerHTML = '<div class="muted-note">Brak zapisanych plików WAV dla tej osoby. Nagraj próbkę mikrofonem lub wgraj plik audio powyżej.</div>';
    } else {
      const srcLabel = (s) => (s === "upload" ? "📁 plik" : (s === "continuous" ? "🏠 nasłuch" : "🎙️ mikrofon"));
      listEl.innerHTML = samples.map((sp, i) => {
        const pidQ = encodeURIComponent(vpModalState.personId);
        const sidQ = encodeURIComponent(sp.sample_id);
        const playUrl = `/api/audio/biometrics/sample?person_id=${pidQ}&sample_id=${sidQ}`;
        const dlUrl = `${playUrl}&download=1`;
        const durSec = ((sp.duration_ms || 0) / 1000).toFixed(1);
        const kb = Math.max(1, Math.round((sp.size_bytes || 0) / 1024));
        const lblPart = sp.label ? ` • <span class="muted-note">„${esc(sp.label.slice(0, 42))}”</span>` : "";
        return `<div class="vp-sample-row">
          <div class="vp-sample-meta">
            <strong>#${samples.length - i}</strong>
            <span class="pill pill-muted">${srcLabel(sp.source)}</span>
            <span>${durSec} s (${kb} KB)</span>
            <span class="muted-note">${esc(fmtTime(sp.created_at))}</span>${lblPart}
          </div>
          <div class="btn-row">
            <button type="button" class="btn btn-secondary btn-xs" data-vp-play-url="${esc(playUrl)}" title="Odsłuchaj nagraną próbkę WAV">▶️ Odsłuchaj</button>
            <a class="btn btn-secondary btn-xs" href="${esc(dlUrl)}" download title="Pobierz próbkę jako plik WAV 16 kHz">⬇️ Pobierz WAV</a>
            <button type="button" class="btn btn-danger btn-xs" data-vp-del-sample="${esc(sp.sample_id)}" title="Usuń tę próbkę i przelicz wektor głosu z pozostałych">🗑️</button>
          </div>
        </div>`;
      }).join("");
    }
  }
  $("#btn-vp-delete")?.classList.toggle("hidden", !meta);
}

async function uploadVoiceprintFile(file) {
  if (!vpModalState || !file) return;
  if (file.size > 12 * 1024 * 1024) {
    showToast("Plik przekracza limit 12 MiB", true);
    return;
  }
  $("#vp-feedback").innerHTML = `<div class="muted-note">📁 Przetwarzam plik „${esc(file.name)}” (dekodowanie + wektor CAM++_LM)…</div>`;
  try {
    const b64 = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const s = String(reader.result || "");
        const idx = s.indexOf(",");
        resolve(idx >= 0 ? s.slice(idx + 1) : s);
      };
      reader.onerror = () => reject(new Error("Nie udało się odczytać pliku"));
      reader.readAsDataURL(file);
    });
    const res = await apiJson("/api/audio/biometrics/enroll", {
      method: "POST",
      body: JSON.stringify({
        person_id: vpModalState.personId,
        audio_b64: b64,
        source: "upload",
        label: file.name,
      }),
    });
    biometricsCache = res.biometrics || biometricsCache;
    syncPersonSelectorsAcrossUI();
    renderBiometricsCard();
    renderPersonsTable();
    if (activeTab === "persons") renderBiometricsHub();
    refreshVoiceprintModalStatus();
    const consTag = res.consistency_with_previous != null
      ? ` • zgodność z poprzednimi: <strong>${Math.round(res.consistency_with_previous * 100)}%</strong>`
      : "";
    $("#vp-feedback").innerHTML = `<div class="alert alert-ok">✅ Wgrano i zapisano próbkę #${res.samples_count} z pliku „${esc(file.name)}” (${(res.audio_ms / 1000).toFixed(1)} s${consTag}).</div>`;
    showToast(`🧬 Dodano próbkę z pliku dla ${res.display_name}`);
  } catch (err) {
    $("#vp-feedback").innerHTML = `<div class="alert alert-err">❌ ${esc(err.message)}</div>`;
  }
}

function closeVoiceprintModal() {
  if (vpActiveRec) { vpActiveRec.stop(true); vpActiveRec = null; }
  const recBtn = $("#btn-vp-record");
  if (recBtn) { recBtn.classList.remove("recording"); recBtn.textContent = "🎙️ Nagraj próbkę (kliknij aby zacząć / zakończyć)"; }
  $("#voiceprint-modal")?.classList.add("hidden");
  vpModalState = null;
}

async function toggleVoiceprintEnrollmentRecording() {
  if (!vpModalState) return;
  const recBtn = $("#btn-vp-record");
  if (vpActiveRec) {
    vpActiveRec.stop(false);
    vpActiveRec = null;
    return;
  }
  recBtn.classList.add("recording");
  recBtn.textContent = "⏹️ Nagrywam… kliknij aby zapisać próbkę";
  $("#vp-feedback").innerHTML = '<div class="muted-note">🎙️ Mów wyraźnie do mikrofonu (2–5 s)…</div>';

  vpActiveRec = await startManual16kWavRecorder({
    maxMs: 6500,
    vuSelector: "#vp-vu-fill",
    timerSelector: "#vp-rec-timer",
    onStop: async (wavB64, cancelled) => {
      vpActiveRec = null;
      recBtn.classList.remove("recording");
      recBtn.textContent = "🎙️ Nagraj kolejną próbkę (kliknij aby zacząć / zakończyć)";
      if (cancelled || !wavB64 || !vpModalState) return;
      $("#vp-feedback").innerHTML = '<div class="muted-note">🧬 Wyznaczam wektor głosu CAM++_LM…</div>';
      try {
        const res = await apiJson("/api/audio/biometrics/enroll", {
          method: "POST",
          body: JSON.stringify({
            person_id: vpModalState.personId,
            audio_b64: wavB64,
            source: "mic",
            label: VOICE_ENROLL_PHRASES[vpModalState.phraseIdx] || "",
          }),
        });
        biometricsCache = res.biometrics || biometricsCache;
        syncPersonSelectorsAcrossUI();
        renderBiometricsCard();
        renderPersonsTable();
        if (activeTab === "persons") renderBiometricsHub();
        refreshVoiceprintModalStatus();
        vpModalState.phraseIdx = (vpModalState.phraseIdx + 1) % VOICE_ENROLL_PHRASES.length;
        $("#vp-phrase-text").textContent = `„${VOICE_ENROLL_PHRASES[vpModalState.phraseIdx]}”`;
        const consTag = res.consistency_with_previous != null
          ? ` • zgodność z poprzednimi: <strong>${Math.round(res.consistency_with_previous * 100)}%</strong>`
          : "";
        $("#vp-feedback").innerHTML = `<div class="alert alert-ok">✅ Zapisano próbkę #${res.samples_count} (${(res.audio_ms / 1000).toFixed(1)} s${consTag}). Wzorzec zaktualizowany lokalnie i natychmiast aktywny w trybie „Auto” oraz domowym <code>audio-gateway</code>.</div>`;
        showToast(`🧬 Zapisano próbkę głosu #${res.samples_count} dla ${res.display_name}`);
      } catch (err) {
        $("#vp-feedback").innerHTML = `<div class="alert alert-err">❌ ${esc(err.message)}</div>`;
      }
    },
  });
  if (!vpActiveRec) {
    recBtn.classList.remove("recording");
    recBtn.textContent = "🎙️ Nagraj próbkę (kliknij aby zacząć / zakończyć)";
  }
}

async function runBiometricsVerifyTest() {
  const btn = $("#btn-bio-verify");
  const box = $("#bio-verify-box");
  if (vpActiveRec) {
    vpActiveRec.stop(false);
    vpActiveRec = null;
    return;
  }
  btn.classList.add("recording");
  btn.textContent = "⏹️ Mów przez 2–3 s (kliknij aby sprawdzić)";
  box.innerHTML = '<div class="alert alert-info">🎙️ Nagrywam próbkę testową (maks. 4 s)… powiedz dowolne zdanie po polsku.</div>';
  vpActiveRec = await startManual16kWavRecorder({
    maxMs: 4000,
    onStop: async (wavB64, cancelled) => {
      vpActiveRec = null;
      btn.classList.remove("recording");
      btn.textContent = "🧪 Testuj rozpoznawanie głosu";
      if (cancelled || !wavB64) { box.innerHTML = ""; return; }
      box.innerHTML = '<div class="muted-note">🧬 Porównuję głos z zapisanymi wzorcami…</div>';
      try {
        const r = await apiJson("/api/audio/biometrics/verify", {
          method: "POST",
          body: JSON.stringify({ audio_b64: wavB64 }),
        });
        renderBiometricsVerifyResult(r);
        await loadBiometricsInbox({ silent: true });
      } catch (err) {
        box.innerHTML = `<div class="alert alert-err">❌ ${esc(err.message)}</div>`;
      }
    },
  });
  if (!vpActiveRec) {
    btn.classList.remove("recording");
    btn.textContent = "🧪 Testuj rozpoznawanie głosu";
  }
}

async function loadBridgeContactsDiscovery() {
  const plat = $("#contacts-platform-filter")?.value || "";
  const q = ($("#contacts-search")?.value || "").trim();
  const unm = $("#contacts-only-unmapped")?.checked ? "1" : "0";
  const data = await apiJson(
    `/api/persons/contacts?platform=${encodeURIComponent(plat)}&q=${encodeURIComponent(q)}&only_unmapped=${unm}&limit=120`
  );
  contactsCache = data.contacts || [];
  if ($("#contacts-count-pill")) $("#contacts-count-pill").textContent = `${contactsCache.length} kontaktów`;

  const personOpts = personsCache
    .map((p) => `<option value="${esc(p.person_id)}">${esc(p.display_name)} (${esc(p.relation)})</option>`)
    .join("");

  const tbody = $("#contacts-discovery-tbody");
  if (!tbody) return;
  tbody.innerHTML = contactsCache.length
    ? contactsCache.map((c, idx) => {
        const platIcon = c.platform === "whatsapp" ? "💚 WhatsApp" : (c.platform === "messenger" ? "💙 Messenger" : "💬 Signal");
        const statusHtml = c.mapped_person_id
          ? `<button type="button" class="person-link-pill" data-open-person="${esc(c.mapped_person_id)}" title="Podświetl tę osobę w tabeli Katalogu osób">✅ ${esc(c.mapped_person_name)}</button>`
          : `<span class="pill pill-warn">○ Niezmapowany</span>`;
        const idParts = [
          c.phone ? `<code>${esc(c.phone)}</code>` : "",
          c.contact_id ? `<div class="muted-note"><code>${esc(c.contact_id)}</code></div>` : "",
        ].filter(Boolean).join("");
        return `<tr>
          <td><span class="pill pill-purple">${platIcon}</span></td>
          <td><strong>${esc(c.display_name || "—")}</strong><div class="muted-note">${esc(c.source || "")}</div></td>
          <td>${idParts || '<span class="muted-note">—</span>'}</td>
          <td><strong>${c.msg_count ?? 0}</strong></td>
          <td>${statusHtml}</td>
          <td>
            <div class="inline-controls">
              <select class="select-sm contact-link-select" data-contact-idx="${idx}" style="max-width:170px">
                <option value="">Wybierz osobę…</option>
                ${personOpts}
              </select>
              <button type="button" class="btn btn-primary btn-sm" data-link-contact-idx="${idx}" title="Przypisz ten kontakt do wybranej osoby">🔗 Przypisz</button>
              ${!c.mapped_person_id ? `<button type="button" class="btn btn-secondary btn-sm" data-create-person-contact-idx="${idx}" title="Utwórz nową osobę z tego kontaktu">+ Nowa</button>` : ""}
            </div>
          </td>
        </tr>`;
      }).join("")
    : '<tr><td colspan="6" class="muted-note">Brak kontaktów pasujących do filtra.</td></tr>';
}

function openPersonModal(person = null) {
  const modal = $("#person-modal");
  if (!modal) return;
  const isNew = !person;
  const isOwner = person && (person.person_id === "przemek" || person.person_id === "marta");
  $("#person-modal-title").textContent = isNew ? "👤 Dodaj nową osobę do katalogu" : `👤 Edycja: ${person.display_name}`;
  $("#pf-display-name").value = person ? person.display_name : "";
  $("#pf-person-id").value = person ? person.person_id : "";
  $("#pf-person-id").disabled = !isNew;
  $("#pf-relation").value = person ? person.relation : "znajomy";
  $("#pf-gender").value = person ? person.grammatical_gender : "m";
  $("#pf-voice-access").value = person ? person.voice_access : "none";
  $("#pf-voice-access").disabled = !!isOwner;
  $("#pf-phone").value = person ? (person.phone_number || "") : "";
  const extraPhones = person ? (person.phone_numbers || []).filter((x) => x !== person.phone_number) : [];
  $("#pf-phones-extra").value = extraPhones.join(", ");
  $("#pf-signal-id").value = person ? (person.signal_id || "") : "";
  $("#pf-whatsapp-ids").value = person ? (person.whatsapp_ids || []).join(", ") : "";
  $("#pf-messenger-ids").value = person ? (person.messenger_ids || []).join(", ") : "";
  $("#pf-messenger-names").value = person ? (person.messenger_names || []).join(", ") : "";
  $("#pf-aliases").value = person ? (person.aliases || []).join(", ") : "";
  $("#pf-address-form").value = person ? (person.address_form || "ty") : "ty";
  if ($("#pf-notify-service")) $("#pf-notify-service").value = person ? (person.notify_service || "") : "";
  $("#pf-notes").value = person ? (person.notes || "") : "";
  if ($("#pf-greet-by-name")) $("#pf-greet-by-name").checked = person ? (person.greet_by_name !== false) : true;
  if ($("#pf-sync-kg")) $("#pf-sync-kg").checked = true;
  if ($("#pf-remap-messages")) $("#pf-remap-messages").checked = true;
  if ($("#pf-reclassify-scopes")) $("#pf-reclassify-scopes").checked = !!isOwner;
  const nf = (person && person.name_forms) || {};
  for (const k of ["D", "C", "B", "N", "Ms", "W"]) {
    const el = $(`#pf-nf-${k}`);
    if (el) el.value = nf[k] || "";
  }
  modal.classList.remove("hidden");
  $("#pf-display-name").focus();
}

function closePersonModal() {
  $("#person-modal")?.classList.add("hidden");
}

async function savePersonForm(e) {
  e.preventDefault();
  const nf = {};
  for (const k of ["D", "C", "B", "N", "Ms", "W"]) {
    const v = ($(`#pf-nf-${k}`)?.value || "").trim();
    if (v) nf[k] = v;
  }
  const payload = {
    person_id: ($("#pf-person-id").value || "").trim(),
    display_name: ($("#pf-display-name").value || "").trim(),
    relation: ($("#pf-relation").value || "znajomy").trim(),
    grammatical_gender: $("#pf-gender").value,
    voice_access: $("#pf-voice-access").value,
    phone_number: ($("#pf-phone").value || "").trim(),
    phone_numbers: ($("#pf-phones-extra").value || "").trim(),
    signal_id: ($("#pf-signal-id").value || "").trim(),
    whatsapp_ids: ($("#pf-whatsapp-ids").value || "").trim(),
    messenger_ids: ($("#pf-messenger-ids").value || "").trim(),
    messenger_names: ($("#pf-messenger-names").value || "").trim(),
    aliases: ($("#pf-aliases").value || "").trim(),
    address_form: $("#pf-address-form").value,
    notify_service: ($("#pf-notify-service")?.value || "").trim(),
    greet_by_name: $("#pf-greet-by-name") ? !!$("#pf-greet-by-name").checked : true,
    notes: ($("#pf-notes").value || "").trim(),
    name_forms: nf,
    sync_kg: $("#pf-sync-kg") ? !!$("#pf-sync-kg").checked : true,
    remap_messages: $("#pf-remap-messages") ? !!$("#pf-remap-messages").checked : true,
    reclassify_scopes: $("#pf-reclassify-scopes") ? !!$("#pf-reclassify-scopes").checked : false,
  };
  const res = await apiJson("/api/persons/save", { method: "POST", body: JSON.stringify(payload) });
  closePersonModal();
  await loadPersonsDirectorySilent();
  const rm = res.remap || {};
  showToast(`Zapisano ${res.person.display_name} • zmapowanych wiad.: ${rm.mapped ?? 0}`);
  if (activeTab === "persons") await loadPersonsTab();
  else await refreshActiveTab();
}

function closePersonMergeModal() {
  $("#person-merge-modal")?.classList.add("hidden");
}

function openPersonMergeModal(preselectPid = null) {
  const modal = $("#person-merge-modal");
  if (!modal) return;
  const srcSel = $("#pm-source");
  const dstSel = $("#pm-target");
  if (!srcSel || !dstSel) return;

  const list = [...(personsCache || [])].sort((a, b) =>
    String(a.display_name || "").localeCompare(String(b.display_name || ""), "pl")
  );
  const nonOwners = list.filter((p) => p.person_id !== "przemek" && p.person_id !== "marta");
  if (list.length < 2 || nonOwners.length < 1) {
    showToast("Potrzeba co najmniej jednego kontaktu poza Przemkiem/Martą, aby scalić duplikaty.", true);
    return;
  }

  const fmtOpt = (p) => {
    const mc = (p.message_counts || {}).total || 0;
    const ph = p.phone_number ? ` • ${p.phone_number}` : "";
    return `${p.display_name} (${p.person_id}${ph}${mc ? ` • ${mc} wiad.` : ""})`;
  };
  srcSel.innerHTML = nonOwners.map((p) => `<option value="${esc(p.person_id)}">${esc(fmtOpt(p))}</option>`).join("");
  dstSel.innerHTML = list.map((p) => `<option value="${esc(p.person_id)}">${esc(fmtOpt(p))}</option>`).join("");

  const isOwnerPre = preselectPid === "przemek" || preselectPid === "marta";
  if (preselectPid && !isOwnerPre && nonOwners.some((p) => p.person_id === preselectPid)) {
    srcSel.value = preselectPid;
    const alt = list.find((p) => p.person_id !== preselectPid);
    if (alt) dstSel.value = alt.person_id;
  } else if (preselectPid && isOwnerPre) {
    dstSel.value = preselectPid;
    srcSel.value = nonOwners[0].person_id;
  } else {
    srcSel.value = nonOwners[0].person_id;
    const alt = list.find((p) => p.person_id !== srcSel.value);
    if (alt) dstSel.value = alt.person_id;
  }

  modal.classList.remove("hidden");
  previewPersonMerge().catch((err) => {
    if ($("#pm-preview-box")) $("#pm-preview-box").innerHTML = `⚠️ ${esc(err.message)}`;
  });
}

async function previewPersonMerge() {
  const srcId = $("#pm-source")?.value || "";
  const dstId = $("#pm-target")?.value || "";
  const box = $("#pm-preview-box");
  const btn = $("#btn-person-merge-confirm");
  const swapBtn = $("#btn-pm-swap");
  if (swapBtn) {
    const canSwap = !!srcId && !!dstId && dstId !== "przemek" && dstId !== "marta";
    swapBtn.disabled = !canSwap;
  }
  if (!srcId || !dstId || srcId === dstId) {
    if (box) {
      box.className = "alert alert-warn mt-12";
      box.textContent = "Wybierz dwa różne kontakty (źródłowy ≠ docelowy).";
    }
    if (btn) btn.disabled = true;
    return;
  }
  if (box) {
    box.className = "alert alert-info mt-12";
    box.textContent = "⏳ Obliczam podgląd scalenia…";
  }
  if (btn) btn.disabled = true;
  try {
    const data = await apiJson("/api/persons/merge", {
      method: "POST",
      body: JSON.stringify({
        source_person_id: srcId,
        target_person_id: dstId,
        dry_run: true,
        merge_voiceprints: !!$("#pm-merge-vp")?.checked,
        merge_kg: !!$("#pm-merge-kg")?.checked,
      }),
    });
    const c = data.counts || {};
    const m = data.merged_preview || {};
    const kgInfo = c.kg_merge_pair
      ? `🕸️ KG: <strong>${esc(c.kg_merge_pair.source_name)}</strong> → <strong>${esc(c.kg_merge_pair.target_name)}</strong>`
      : "🕸️ KG: brak zduplikowanej encji";
    const vpInfo = (c.voiceprint_wavs_source || c.voiceprint_profile_source)
      ? `🧬 Próbki głosu WAV do przeniesienia: <strong>${c.voiceprint_wavs_source || 0}</strong>`
      : "🧬 Próbki głosu: brak w źródle";
    const mergedIds = [
      ...(m.phone_numbers || []).map((x) => `📱 ${x}`),
      ...(m.messenger_names || []).map((x) => `💙 ${x}`),
      ...(m.aliases || []).map((x) => `alias: ${x}`),
    ];
    if (box) {
      box.className = "alert alert-warn mt-12";
      box.innerHTML = `
        <div><strong>Podgląd:</strong> <code>${esc(data.source?.display_name || srcId)}</code> (<code>${esc(srcId)}</code>) ➔ <strong>${esc(data.target?.display_name || dstId)}</strong> (<code>${esc(dstId)}</code>)</div>
        <div class="dbg-pills mt-4">
          <span class="pill pill-blue">💬 Wiadomości: ${c.messages_archive ?? 0}</span>
          <span class="pill pill-muted">🎙️ L1: ${c.memory_l1 ?? 0}</span>
          <span class="pill pill-muted">🧵 L2: ${c.memory_l2 ?? 0}</span>
          <span class="pill pill-muted">🧠 L3: ${c.memory_l3 ?? 0}</span>
          <span class="pill pill-purple">💚 Sentyment: ${c.sentiment_records ?? 0} wiad. / ${c.sentiment_threads ?? 0} wątk.</span>
        </div>
        <div class="muted-note mt-4">${vpInfo} • ${kgInfo}</div>
        ${mergedIds.length ? `<div class="muted-note mt-4"><strong>Połączone identyfikatory docelowe:</strong> ${mergedIds.slice(0, 10).map((x) => `<code>${esc(x)}</code>`).join(" ")}${mergedIds.length > 10 ? ` (+${mergedIds.length - 10})` : ""}</div>` : ""}
      `;
    }
    if (btn) btn.disabled = false;
  } catch (err) {
    if (box) {
      box.className = "alert alert-err mt-12";
      box.textContent = `❌ ${err.message}`;
    }
    if (btn) btn.disabled = true;
  }
}

async function submitPersonMerge() {
  const srcId = $("#pm-source")?.value || "";
  const dstId = $("#pm-target")?.value || "";
  if (!srcId || !dstId || srcId === dstId) return;
  const srcObj = personsCache.find((p) => p.person_id === srcId);
  const dstObj = personsCache.find((p) => p.person_id === dstId);
  const srcLbl = srcObj ? `${srcObj.display_name} (${srcId})` : srcId;
  const dstLbl = dstObj ? `${dstObj.display_name} (${dstId})` : dstId;
  if (!confirm(`Scalić kontakt „${srcLbl}” do „${dstLbl}” i usunąć duplikat „${srcLbl}”?`)) return;

  const btn = $("#btn-person-merge-confirm");
  if (btn) { btn.disabled = true; btn.textContent = "⏳ Scalanie…"; }
  try {
    const res = await apiJson("/api/persons/merge", {
      method: "POST",
      body: JSON.stringify({
        source_person_id: srcId,
        target_person_id: dstId,
        dry_run: false,
        merge_voiceprints: !!$("#pm-merge-vp")?.checked,
        merge_kg: !!$("#pm-merge-kg")?.checked,
        remap_messages: !!$("#pm-remap")?.checked,
      }),
    });
    closePersonMergeModal();
    const u = res.updated || {};
    const vp = res.voiceprints || {};
    const summary = `Scalono „${res.source_display_name}” → „${res.target_display_name}” (wiad.: ${u.messages_archive ?? 0}, L1: ${u.memory_l1 ?? 0}, L3: ${u.memory_l3 ?? 0}, sentyment: ${u.sentiment_records ?? 0}${vp.wavs_moved ? `, WAV: ${vp.wavs_moved}` : ""})`;
    if ($("#persons-action-result")) {
      $("#persons-action-result").innerHTML = `<div class="alert alert-ok">✅ ${esc(summary)}</div>`;
    }
    showToast(summary);
    await loadPersonsTab();
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "🔀 Scal kontakty"; }
  }
}

// ---------------------------------------------------------------------------
// TAB 4: CHAT INTEGRATIONS (WHATSAPP, MESSENGER, SIGNAL)
// ---------------------------------------------------------------------------

function renderBridgeChatScopesTable() {
  const tbody = $("#chat-scopes-tbody");
  if (!tbody) return;
  const q = ($("#chat-scopes-filter")?.value || "").trim().toLowerCase();
  const scFilter = $("#chat-scopes-scope-filter")?.value || "";
  const platFilter = ($("#chat-scopes-platform-filter")?.value || "").trim().toLowerCase();
  const ownerFilter = ($("#chat-scopes-owner-filter")?.value || "").trim().toLowerCase();
  const typeFilter = ($("#chat-scopes-type-filter")?.value || "all").trim().toLowerCase();
  const filtered = (bridgeChatsCache || []).filter((c) => {
    if (scFilter && !_appMfMatch(c.scope || "", scFilter)) return false;
    if (platFilter && !_appMfMatch(c.platform || "", platFilter)) return false;
    if (typeFilter === "group" && !c.is_group) return false;
    if (typeFilter === "dm" && c.is_group) return false;
    if (ownerFilter) {
      const owners = (Array.isArray(c.seen_by_owners) && c.seen_by_owners.length ? c.seen_by_owners : [c.owner_user_id])
        .filter(Boolean)
        .map((o) => String(o).trim().toLowerCase());
      const okOwner = _appMfMatch(owners, ownerFilter, {
        test: (list, tok) => (tok.toLowerCase() === "shared" ? list.length >= 2 : list.includes(tok.toLowerCase())),
      });
      if (!okOwner) return false;
    }
    if (q && !String(c.chat_name || "").toLowerCase().includes(q) && !String(c.chat_id || "").toLowerCase().includes(q)) return false;
    return true;
  });
  const hhCnt = filtered.filter((c) => c.scope === "HOUSEHOLD").length;
  const vCnt = filtered.filter((c) => String(c.scope || "").startsWith("PRIVATE:")).length;
  const sumEl = $("#chat-scopes-summary");
  if (sumEl) {
    sumEl.textContent = `${filtered.length} z ${bridgeChatsCache.length} czatów (🏠 HOUSEHOLD: ${hhCnt}${debugModeEnabled ? ` • 🔐 Sejfy: ${vCnt}` : ""})`;
  }
  tbody.innerHTML = filtered.map((c) => {
    const isVault = String(c.scope || "").startsWith("PRIVATE:");
    const overrideTag = c.has_override ? ' <span class="pill pill-blue" title="Ręcznie nadpisano w panelu">ręczny</span>' : "";
    const ignTag = c.ignored ? ' <span class="pill pill-err" title="Ten czat jest na liście ignorowanych">🚫 Ignorowany</span>' : "";
    const chatPerson = !c.is_group ? findPersonInCache(c.chat_name) : null;
    const chatPersonBadge = chatPerson ? ` ${personLinkPillHtml(chatPerson)}` : "";
    const seenOwners = Array.isArray(c.seen_by_owners) && c.seen_by_owners.length ? c.seen_by_owners : [c.owner_user_id].filter(Boolean);
    const ownerInfoHtml = seenOwners.length >= 2
      ? `<span class="pill pill-ok" title="Wspólny czat zdeduplikowany z parowań: ${esc(seenOwners.join(", "))}">👥 ${seenOwners.map((o) => esc(o.charAt(0).toUpperCase() + o.slice(1))).join(" + ")}</span>`
      : `właściciel: ${personLinkPillHtml(seenOwners[0] || c.owner_user_id)}`;
    const ignBtn = c.ignored
      ? `<button type="button" class="btn btn-secondary btn-xs" data-unignore-plat="${esc(c.platform)}" data-unignore-id="${esc(c.chat_id)}" data-unignore-name="${esc(c.chat_name)}" title="Przestań ignorować ten czat">✅ Przywróć</button>`
      : `<button type="button" class="btn btn-danger btn-xs" data-ignore-scope-plat="${esc(c.platform)}" data-ignore-scope-id="${esc(c.chat_id)}" title="Ignoruj ten czat (z opcją usunięcia z bazy i pamięci)">🚫 Ignoruj</button>`;
    return `<tr${c.ignored ? ' style="opacity:0.72"' : ""}>
      <td><strong>${esc(c.chat_name)}</strong>${chatPersonBadge}${overrideTag}${ignTag} <button type="button" class="btn btn-secondary btn-xs" data-open-chat-thread="${esc(c.platform)}" data-chat-id="${esc(c.chat_id)}" data-chat-name="${esc(c.chat_name)}" title="Podgląd wątku czatu w dymkach">💬</button><div class="muted-note mt-4">${ownerInfoHtml}</div></td>
      <td><span class="pill pill-purple">${esc(c.platform)}</span> <span class="pill pill-muted">${c.is_group ? "Grupa" : "1:1"}</span></td>
      <td><strong>${c.messages_count}</strong> <span class="muted-note">(L2: ${c.compressed_count})</span></td>
      <td class="muted-note">${fmtTime(c.latest)}</td>
      <td>
        <select class="scope-select ${isVault ? "is-vault" : "is-household"}" data-chat-scope-plat="${esc(c.platform)}" data-chat-scope-id="${esc(c.chat_id)}">
          <option value="HOUSEHOLD" ${c.scope === "HOUSEHOLD" ? "selected" : ""}>🏠 HOUSEHOLD (wspólne)</option>
          <option value="PRIVATE:przemek" ${c.scope === "PRIVATE:przemek" ? "selected" : ""}>🔐 PRIVATE:przemek</option>
          <option value="PRIVATE:marta" ${c.scope === "PRIVATE:marta" ? "selected" : ""}>🔐 PRIVATE:marta</option>
        </select>
      </td>
      <td>${ignBtn}</td>
    </tr>`;
  }).join("") || `<tr><td colspan="6" class="muted-note">${debugModeEnabled ? "Brak zarchiwizowanych czatów pasujących do filtra." : "Brak wspólnych czatów HOUSEHOLD (czaty sejfowe są ukryte w trybie normalnym — włącz tryb Debug, aby zarządzać wszystkimi)."}</td></tr>`;
}

function renderIgnoredChatsTable() {
  const tbody = $("#ignored-chats-tbody");
  const cntPill = $("#ignored-chats-cnt");
  if (!tbody) return;
  const platF = ($("#ignored-plat-filter")?.value || "").trim().toLowerCase();
  const typeF = ($("#ignored-type-filter")?.value || "all").trim().toLowerCase();
  const qF = ($("#ignored-q-filter")?.value || "").trim().toLowerCase();
  const all = bridgeIgnoredCache || [];
  if (cntPill) {
    cntPill.textContent = `${all.length} ignorowanych`;
    cntPill.className = `pill ${all.length > 0 ? "pill-warn" : "pill-muted"}`;
  }
  const filtered = all.filter((c) => {
    if (platF && !_appMfMatch(c.platform || "", platF)) return false;
    if (typeF === "group" && !c.is_group) return false;
    if (typeF === "dm" && c.is_group) return false;
    if (qF) {
      const hay = [c.chat_name, c.chat_id, c.canonical_chat_id, c.reason].map((v) => String(v || "")).join(" ").toLowerCase();
      if (!hay.includes(qF)) return false;
    }
    return true;
  });
  tbody.innerHTML = filtered.length
    ? filtered.map((c) => `<tr>
        <td>
          <strong>${c.is_group ? "👥" : "👤"} ${esc(c.chat_name || c.chat_id)}</strong>
          <div class="muted-note mt-4"><code>${esc(c.chat_id)}</code>${c.owner_user_id ? ` • konto: ${esc(c.owner_user_id)}` : ""}</div>
        </td>
        <td><span class="pill pill-purple">${esc(c.platform)}</span> <span class="pill pill-muted">${c.is_group ? "Grupowy" : "1:1"}</span></td>
        <td>
          ${c.reason ? `<div>${esc(c.reason)}</div>` : '<span class="muted-note">—</span>'}
          <div class="muted-note mt-4">${fmtTime(c.created_at)}</div>
        </td>
        <td>
          ${Number(c.remaining_messages || 0) > 0
            ? `<span class="pill pill-warn">${c.remaining_messages} wiad. w bazie</span>`
            : '<span class="pill pill-ok">0 (czysto)</span>'}
        </td>
        <td>
          <div class="btn-row">
            <button type="button" class="btn btn-secondary btn-xs" data-ign-purge-plat="${esc(c.platform)}" data-ign-purge-id="${esc(c.chat_id)}" title="Sprawdź i usuń pozostałe dane z bazy i pamięci">🧹 Wyczyść dane</button>
            <button type="button" class="btn btn-primary btn-xs" data-unignore-plat="${esc(c.platform)}" data-unignore-id="${esc(c.chat_id)}" data-unignore-name="${esc(c.chat_name || c.chat_id)}" title="Usuń z listy ignorowanych — przyszłe wiadomości i backfill będą znowu działać">✅ Przywróć</button>
          </div>
        </td>
      </tr>`).join("")
    : `<tr><td colspan="5" class="muted-note">${all.length ? "Brak ignorowanych czatów pasujących do filtra." : "Brak ignorowanych czatów — wszystkie 1:1 i grupowe czaty są aktywne."}</td></tr>`;
}

function updateIgnoreModalBtnLabel() {
  const btn = $("#btn-ign-modal-confirm");
  if (!btn) return;
  const delDb = !!$("#ign-modal-del-db")?.checked;
  const delMem = !!$("#ign-modal-del-mem")?.checked;
  if (ignoreModalCtx?.purgeOnly) {
    btn.textContent = (delDb || delMem) ? "🧹 Usuń zaznaczone dane" : "Wybierz co usunąć";
    btn.disabled = !(delDb || delMem);
  } else {
    btn.disabled = false;
    btn.textContent = (delDb || delMem) ? "🚫 Ignoruj i usuń zaznaczone" : "🚫 Ignoruj czat (zachowaj istniejące)";
  }
}

function closeIgnoreChatModal() {
  $("#ignore-chat-modal")?.classList.add("hidden");
  ignoreModalCtx = null;
}

async function openIgnoreChatModal(chatObj, { purgeOnly = false } = {}) {
  const modal = $("#ignore-chat-modal");
  if (!modal || !chatObj) return;
  ignoreModalCtx = {
    platform: String(chatObj.platform || "").toLowerCase(),
    chat_id: String(chatObj.chat_id || ""),
    canonical_chat_id: chatObj.canonical_chat_id || (chatObj.remote_id && chatObj.platform !== "signal" ? `${chatObj.platform}:${chatObj.remote_id}` : null),
    room_id: chatObj.room_id || (String(chatObj.chat_id || "").startsWith("!") ? chatObj.chat_id : null),
    chat_name: String(chatObj.chat_name || chatObj.chat_id || ""),
    is_group: !!chatObj.is_group,
    owner_user_id: String(chatObj.owner_user_id || chatObj.owner || ""),
    purgeOnly: !!purgeOnly,
  };
  $("#ign-modal-title").textContent = purgeOnly
    ? `🧹 Wyczyść dane: ${ignoreModalCtx.chat_name}`
    : `🚫 Ignoruj czat: ${ignoreModalCtx.chat_name}`;
  $("#ign-modal-sub").innerHTML = `<span class="pill pill-purple">${esc(ignoreModalCtx.platform)}</span> <span class="pill pill-muted">${ignoreModalCtx.is_group ? "👥 Grupowy" : "👤 1:1"}</span> <code>${esc(ignoreModalCtx.chat_id)}</code>`;
  if ($("#ign-modal-reason")) {
    $("#ign-modal-reason").value = chatObj.reason || "";
    $("#ign-modal-reason").closest(".edit-field-row")?.classList.toggle("hidden", !!purgeOnly);
  }
  if ($("#ign-modal-del-db")) $("#ign-modal-del-db").checked = !!purgeOnly;
  if ($("#ign-modal-del-mem")) $("#ign-modal-del-mem").checked = !!purgeOnly;
  $("#ign-modal-preview").innerHTML = '<div class="muted-note">⏳ Sprawdzam wpisy w bazie i pamięci Alfreda…</div>';
  updateIgnoreModalBtnLabel();
  modal.classList.remove("hidden");

  try {
    const prev = await apiJson("/api/bridges/ignored-chats/preview", {
      method: "POST",
      body: JSON.stringify(ignoreModalCtx),
    });
    if (!ignoreModalCtx) return;
    if ($("#ign-modal-db-cnt")) {
      $("#ign-modal-db-cnt").textContent = `(${prev.messages ?? 0} wiad., ${prev.digests ?? 0} streszcz., ${(prev.sentiment_records ?? 0) + (prev.sentiment_threads ?? 0)} sentymentu)`;
    }
    if ($("#ign-modal-mem-cnt")) {
      $("#ign-modal-mem-cnt").textContent = `(${prev.l2_sessions ?? 0} wątków L2, ${prev.l3_facts ?? 0} wyłącznych faktów L3)`;
    }
    const samplesHtml = (prev.l3_samples || []).length
      ? `<div class="muted-note mt-4">Przykładowe fakty L3 powiązane wyłącznie z tym czatem:<ul style="margin:4px 0 0 18px;font-size:12px">${prev.l3_samples.map((s) => `<li>${esc(s)}</li>`).join("")}</ul></div>`
      : "";
    const hasAny = (prev.total_db || 0) + (prev.total_memory || 0) > 0;
    $("#ign-modal-preview").innerHTML = hasAny
      ? `<div class="alert alert-warn">
          <strong>W bazie i pamięci znaleziono dane tego czatu:</strong>
          <div class="dbg-pills mt-4">
            <span class="pill pill-purple">💬 Wiadomości: ${prev.messages ?? 0}</span>
            <span class="pill pill-blue">📝 Streszczenia: ${prev.digests ?? 0}</span>
            <span class="pill pill-muted">💚 Sentyment: ${(prev.sentiment_records ?? 0) + (prev.sentiment_threads ?? 0)}</span>
            <span class="pill pill-warn">🧵 Wątki L2: ${prev.l2_sessions ?? 0}</span>
            <span class="pill pill-err">🧠 Wyłączne fakty L3: ${prev.l3_facts ?? 0}</span>
          </div>
          ${samplesHtml}
        </div>`
      : '<div class="alert alert-ok">✅ Ten czat nie ma obecnie żadnych zarchiwizowanych wiadomości ani pamięci L2/L3 w Alfredzie — zostanie jedynie zablokowany na przyszłość.</div>';
  } catch (err) {
    $("#ign-modal-preview").innerHTML = `<div class="alert alert-err">Nie udało się sprawdzić podglądu: ${esc(err.message)}</div>`;
  }
}

async function submitIgnoreChatModal() {
  if (!ignoreModalCtx) return;
  const btn = $("#btn-ign-modal-confirm");
  if (btn) btn.disabled = true;
  try {
    const deleteDb = !!$("#ign-modal-del-db")?.checked;
    const deleteMem = !!$("#ign-modal-del-mem")?.checked;
    const endpoint = ignoreModalCtx.purgeOnly ? "/api/bridges/ignored-chats/purge" : "/api/bridges/ignored-chats";
    const payload = {
      ...ignoreModalCtx,
      reason: ($("#ign-modal-reason")?.value || "").trim(),
      delete_db: deleteDb,
      delete_memory: deleteMem,
    };
    const res = await apiJson(endpoint, {
      method: "POST",
      body: JSON.stringify(payload),
    });
    const purged = ignoreModalCtx.purgeOnly ? res : res.purged;
    const pMsg = purged
      ? ` • usunięto: ${purged.messages ?? 0} wiad., ${purged.digests ?? 0} streszcz., ${purged.l2_sessions ?? 0} L2, ${purged.l3_facts ?? 0} L3`
      : "";
    const undoMsg = res.undo_snapshot_id ? " (zapisano punkt Undo)" : "";
    showToast(`${ignoreModalCtx.purgeOnly ? "🧹 Wyczyszczono" : "🚫 Zignorowano"} „${ignoreModalCtx.chat_name}”${pMsg}${undoMsg}`);
    closeIgnoreChatModal();
    await loadBridgesTab();
    if (backfillCatalogAll.length) await loadBackfillChatsCatalog(false);
  } catch (err) {
    showToast(`Błąd operacji: ${err.message}`, true);
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function unignoreChatAction(plat, cid, name) {
  try {
    await apiJson("/api/bridges/ignored-chats/remove", {
      method: "POST",
      body: JSON.stringify({ platform: plat, chat_id: cid }),
    });
    showToast(`✅ Przestano ignorować „${name || cid}” (${plat})`);
    await loadBridgesTab();
    if (backfillCatalogAll.length) await loadBackfillChatsCatalog(false);
  } catch (err) {
    showToast(`Błąd przywracania czatu: ${err.message}`, true);
  }
}

async function loadBridgesTab() {
  const data = await apiJson("/api/bridges/accounts");
  if (typeof data.debug_mode === "boolean") setDebugModeUI(data.debug_mode);
  const br = data.health || {};
  $("#bridge-health-cards").innerHTML = Object.entries(br).map(([name, info]) => {
    const ok = info.status === "ok";
    return `<div class="kpi-card">
      <div class="card-header"><div class="kpi-title">${esc(name)}</div><span class="pill ${ok ? "pill-ok" : "pill-err"}">${ok ? "OK" : "DOWN"}</span></div>
      <div class="kpi-sub">HTTP ${esc(info.http)} • ${esc((info.detail || "").slice(0, 48))}</div>
    </div>`;
  }).join("");

  const rp = data.resident_phones || {};
  const rpEl = $("#resident-phones-pill");
  if (rpEl) {
    rpEl.innerHTML = `Domownicy: <span class="pill-link" data-open-person="przemek" title="Edytuj profil Przemka w Katalogu osób">👤 Przemek (${esc(rp.przemek || "brak")})</span> • <span class="pill-link" data-open-person="marta" title="Edytuj profil Marty w Katalogu osób">👤 Marta (${esc(rp.marta || "brak")})</span>`;
  }
  if (data.default_backfill_days !== undefined && data.default_backfill_days !== null) {
    const dStr = String(data.default_backfill_days);
    ["#bf-days", "#bf-sel-days", "#wa-pair-backfill-days", "#fb-pair-backfill-days"].forEach((sel) => {
      const el = $(sel);
      if (el && Array.from(el.options).some((o) => o.value === dStr)) el.value = dStr;
    });
  }
  if (data.backfill_job) {
    renderBackfillStatus({ job: data.backfill_job });
    if (data.backfill_job.running && !backfillPollTimer) {
      backfillPollTimer = setInterval(() => {
        if (!document.hidden && !backfillPollInFlight) loadBackfillStatus();
      }, 2500);
    }
  }
  bridgeChatsCache = data.chats || [];
  bridgeIgnoredCache = data.ignored_chats || [];
  renderIgnoredChatsTable();
  // Populate any extra paired owner names dynamically in #chat-scopes-owner-filter while preserving selection
  const ownerSel = $("#chat-scopes-owner-filter");
  if (ownerSel) {
    const prevO = ownerSel.value || "";
    const extraOwners = new Set();
    for (const c of bridgeChatsCache) {
      const list = Array.isArray(c.seen_by_owners) && c.seen_by_owners.length ? c.seen_by_owners : [c.owner_user_id];
      for (const o of list) {
        const low = String(o || "").trim().toLowerCase();
        if (low && low !== "przemek" && low !== "marta") extraOwners.add(low);
      }
    }
    const baseOpts = [
      '<option value="">👤 Wszystkie parowania</option>',
      '<option value="przemek">👤 Sparował: Przemek</option>',
      '<option value="marta">👤 Sparowała: Marta</option>',
      '<option value="shared">👥 Wspólne (oboje)</option>',
    ];
    for (const eo of Array.from(extraOwners).sort()) {
      const disp = findPersonInCache(eo)?.display_name || eo;
      baseOpts.push(`<option value="${esc(eo)}">👤 Sparował(a): ${esc(disp)}</option>`);
    }
    ownerSel.innerHTML = baseOpts.join("");
    if (Array.from(ownerSel.options).some((o) => o.value === prevO)) ownerSel.value = prevO;
  }
  renderBridgeChatScopesTable();

  // Populate #bf-account dynamically with all paired accounts (or all)
  const bfAcctSel = $("#bf-account");
  if (bfAcctSel) {
    const prevVal = bfAcctSel.value || "all";
    const opts = [
      { v: "all", lbl: "🌐 Wszystkie sparowane konta" },
      { v: "przemek", lbl: "👤 @przemek (wszystkie jego mostki)" },
      { v: "marta", lbl: "👤 @marta (wszystkie jej mostki)" },
    ];
    for (const [plat, icon, pname] of [["whatsapp", "💚", "WhatsApp"], ["messenger", "💙", "Messenger"]]) {
      for (const r of (data[plat]?.residents || [])) {
        if (!r.connected) continue;
        const info = (r.logins || []).map((l) => l.remote_name || l.phone || l.login_id).filter(Boolean).join(", ");
        opts.push({
          v: `${plat}:${r.owner}`,
          lbl: `${icon} ${pname}: @${r.owner}${info ? ` (${info})` : ""}`,
        });
      }
    }
    for (const a of (data.signal?.accounts || [])) {
      if (a.number) {
        const nm = a.display_name || findPersonInCache(a.number)?.display_name || "";
        opts.push({ v: `signal:${a.number}`, lbl: `💬 Signal: ${nm ? `${nm} (${a.number})` : a.number}` });
      }
    }
    bfAcctSel.innerHTML = opts.map((o) => `<option value="${esc(o.v)}">${esc(o.lbl)}</option>`).join("");
    if (opts.some((o) => o.v === prevVal)) bfAcctSel.value = prevVal;
  }

  // Keep WhatsApp / Messenger / Signal resident dropdowns synced with dynamic adult household residents
  const dynResidents = Array.isArray(data.residents) && data.residents.length
    ? data.residents
    : [
        { owner: "przemek", display_name: "Przemek", phone_number: data.resident_phones?.przemek || "" },
        { owner: "marta", display_name: "Marta", phone_number: data.resident_phones?.marta || "" },
      ];
  for (const selId of ["#wa-user", "#fb-user"]) {
    const sel = $(selId);
    if (!sel) continue;
    const prevU = sel.value || "przemek";
    sel.innerHTML = dynResidents
      .map((r) => `<option value="${esc(r.owner)}">@${esc(r.owner)}:alfred.local (${esc(r.display_name || r.owner)})</option>`)
      .join("");
    if (dynResidents.some((r) => r.owner === prevU)) sel.value = prevU;
  }
  const sigPairSel = $("#signal-pair-owner");
  if (sigPairSel) {
    const prevS = sigPairSel.value;
    sigPairSel.innerHTML = dynResidents
      .map((r) => `<option value="${esc(r.owner)}">${esc(r.display_name || r.owner)}${r.phone_number ? ` (${esc(r.phone_number)})` : ""}</option>`)
      .join("") + `<option value="">Inne urządzenie / dedykowany numer</option>`;
    if (Array.from(sigPairSel.options).some((o) => o.value === prevS)) sigPairSel.value = prevS;
  }

  // Visual Paired Accounts Cards (WhatsApp RO, Messenger RO, Signal 1:1)
  const renderArchiveDropdown = (plat, acctKey) => `
    <details class="archive-dd">
      <summary class="btn btn-secondary btn-sm">📥 Archiwum ▾</summary>
      <div class="archive-dd-menu">
        <button type="button" class="archive-dd-item" data-acct-backfill-plat="${esc(plat)}" data-acct-backfill-key="${esc(acctKey)}" data-acct-backfill-days="90">📅 3 miesiące (90 dni)</button>
        <button type="button" class="archive-dd-item" data-acct-backfill-plat="${esc(plat)}" data-acct-backfill-key="${esc(acctKey)}" data-acct-backfill-days="180">📅 6 miesięcy (180 dni)</button>
        <button type="button" class="archive-dd-item" data-acct-backfill-plat="${esc(plat)}" data-acct-backfill-key="${esc(acctKey)}" data-acct-backfill-days="365">📅 12 miesięcy (365 dni)</button>
        <button type="button" class="archive-dd-item" data-acct-backfill-plat="${esc(plat)}" data-acct-backfill-key="${esc(acctKey)}" data-acct-backfill-days="0">♾️ Pełna historia</button>
      </div>
    </details>`;

  const renderMatrixCard = (plat, title, accentIcon, obj) => {
    const st = obj.stats || {};
    const anyOn = (obj.paired_count || 0) > 0;
    const rowsHtml = (obj.residents || []).map((r) => {
      const loginInfo = (r.logins || []).map((l) => l.remote_name || l.phone || l.login_id).join(", ");
      const statusBadge = r.connected
        ? `<span class="pill pill-ok">● POŁĄCZONY</span>`
        : `<span class="pill pill-muted">○ Niesparowany</span>`;
      const actionBtns = r.connected
        ? `${renderArchiveDropdown(plat, `${plat}:${r.owner}`)}
           <button type="button" class="btn btn-danger btn-sm" data-quick-logout="${esc(plat)}" data-owner="${esc(r.owner)}">🔓 Wyloguj</button>`
        : `<button type="button" class="btn btn-primary btn-sm" data-quick-pair="${esc(plat)}" data-owner="${esc(r.owner)}">${plat === "whatsapp" ? "📷 Paruj QR" : "🍪 Połącz"}</button>`;
      return `<div class="acct-row ${r.connected ? "is-on" : ""}">
        <div>
          <div class="acct-title">${personLinkPillHtml(r.owner, { label: `@${r.owner}` })} ${statusBadge}</div>
          <div class="acct-sub">${r.connected ? `${esc(loginInfo)} • ${r.bridged_chats} czatów w mostku` : (r.has_matrix_token ? "Gotowy do parowania" : "Brak tokenu Matrix")}</div>
        </div>
        <div class="btn-row">${actionBtns}</div>
      </div>`;
    }).join("");
    return `<div class="acct-card ${anyOn ? "connected" : ""}">
      <div class="card-header">
        <div><strong>${accentIcon} ${title}</strong><div class="acct-sub">Tryb: Hard Read-Only (Caddy :8009)</div></div>
        <span class="pill ${anyOn ? "pill-ok" : "pill-muted"}">${obj.paired_count || 0} sparow.</span>
      </div>
      ${rowsHtml}
      <div class="kv-row"><span class="kv-key">Wiadomości w archiwum</span><span class="kv-val"><strong>${st.messages_total ?? 0}</strong> (🎙️ ${st.voice_count ?? 0})</span></div>
      <div class="kv-row"><span class="kv-key">Kompresja L2/L3</span><span class="kv-val">${st.compressed_count ?? 0} gotowe • ${st.uncompressed_count ?? 0} czeka</span></div>
      <div class="kv-row"><span class="kv-key">Zarchiwizowane czaty / ostatnia</span><span class="kv-val">${st.unique_chats ?? 0} • ${fmtTime(st.latest)}</span></div>
    </div>`;
  };

  const sig = data.signal || {};
  const sigOn = (sig.paired_count || 0) > 0;
  const sigResidents = Array.isArray(sig.residents) && sig.residents.length
    ? sig.residents
    : dynResidents.map((r) => {
        const hit = (sig.accounts || []).find((a) => a.owner === r.owner || (r.phone_number && a.number && a.number.slice(-9) === String(r.phone_number).replace(/\D+/g, "").slice(-9)));
        return {
          owner: r.owner,
          display_name: r.display_name || r.owner,
          expected_phone: r.phone_number || "",
          connected: !!hit,
          number: hit?.number || "",
          worker_connected: !!hit?.worker_connected,
        };
      });
  const sigExtra = Array.isArray(sig.extra_accounts) ? sig.extra_accounts : [];
  const sigResRows = sigResidents.map((r) => {
    const statusBadge = r.connected
      ? `<span class="pill pill-ok">● POŁĄCZONY</span>${r.worker_connected ? ' <span class="pill pill-blue" title="Aktywny nasłuch WebSocket">live</span>' : ""}`
      : `<span class="pill pill-muted">○ Niesparowany</span>`;
    const subTxt = r.connected
      ? `${esc(r.number)} • Notatka dla siebie (sejf) + Grupy`
      : `${r.expected_phone ? `${esc(r.expected_phone)} • ` : ""}Gotowy do parowania QR (Linked Device)`;
    const actionBtns = r.connected
      ? `${renderArchiveDropdown("signal", `signal:${r.number}`)}
         <button type="button" class="btn btn-danger btn-sm" data-signal-logout-num="${esc(r.number)}" data-owner="${esc(r.owner)}">🔓 Wyloguj</button>`
      : `<button type="button" class="btn btn-primary btn-sm" data-signal-qr-btn="1" data-owner="${esc(r.owner)}" data-expected-phone="${esc(r.expected_phone || "")}">📷 Paruj QR</button>`;
    return `<div class="acct-row ${r.connected ? "is-on" : ""}">
      <div>
        <div class="acct-title">${personLinkPillHtml(r.owner, { label: `@${r.owner}` })} ${statusBadge}</div>
        <div class="acct-sub">${subTxt}</div>
      </div>
      <div class="btn-row">${actionBtns}</div>
    </div>`;
  }).join("");
  const sigExtraRows = sigExtra.map((a) => {
    const sigPerson = findPersonInCache(a.number);
    const sigOwnerBadge = sigPerson ? ` ${personLinkPillHtml(sigPerson)}` : "";
    return `<div class="acct-row is-on">
      <div>
        <div class="acct-title">${esc(a.number)}${sigOwnerBadge} <span class="pill pill-ok">● POŁĄCZONY</span></div>
        <div class="acct-sub">Dodatkowe / dedykowane konto Signal</div>
      </div>
      <div class="btn-row">
        ${renderArchiveDropdown("signal", `signal:${a.number}`)}
        <button type="button" class="btn btn-danger btn-sm" data-signal-logout-num="${esc(a.number)}" data-owner="${esc(a.owner || "")}">🔓 Wyloguj</button>
      </div>
    </div>`;
  }).join("");
  const sigHeaderBadge = sigExtra.length
    ? `${sig.paired_count || 0} kont`
    : `${sig.paired_count || 0}/${sigResidents.length} sparow.`;

  const sigCard = `<div class="acct-card ${sigOn ? "connected" : ""}">
    <div class="card-header">
      <div><strong>💬 Signal 1:1 i Grupy</strong><div class="acct-sub">Dwukierunkowy czat i sejfy dla każdego domownika</div></div>
      <span class="pill ${sigOn ? "pill-ok" : "pill-warn"}">${esc(sigHeaderBadge)}</span>
    </div>
    ${sigResRows}${sigExtraRows}
    <div class="kv-row"><span class="kv-key">Daemon signal-api</span><span class="kv-val">${sig.ok ? `<span class="pill pill-ok">v${esc(sig.about?.version || "?")} (${esc(sig.about?.mode || "?")})</span>` : `<span class="pill pill-err">OFFLINE</span>`}</span></div>
    <div class="kv-row"><span class="kv-key">Wiadomości w archiwum</span><span class="kv-val"><strong>${sig.stats?.messages_total ?? 0}</strong> (czeka L2: ${sig.stats?.uncompressed_count ?? 0})</span></div>
    <div class="btn-row mt-8" style="justify-content:flex-end">
      <button type="button" class="btn btn-secondary btn-xs" data-signal-qr-btn="1" data-owner="">➕ Paruj kolejne konto / numer</button>
    </div>
  </div>`;

  $("#paired-accounts-grid").innerHTML =
    renderMatrixCard("whatsapp", "WhatsApp E2EE", "💚", data.whatsapp || {}) +
    renderMatrixCard("messenger", "Facebook Messenger", "💙", data.messenger || {}) +
    sigCard;

  const fbE2eePill = $("#fb-e2ee-backfill-pill");
  if (fbE2eePill) {
    const e2eeOn = data.messenger?.e2ee_backfill_enabled;
    if (e2eeOn === true) {
      fbE2eePill.textContent = "🔐 E2EE Backfill (PIN): WŁĄCZONY";
      fbE2eePill.className = "pill pill-ok";
    } else if (e2eeOn === false) {
      fbE2eePill.textContent = "⚪ E2EE Backfill (PIN): wyłączony";
      fbE2eePill.className = "pill pill-warn";
    } else {
      fbE2eePill.textContent = "🔐 E2EE Backfill: nieznany";
      fbE2eePill.className = "pill pill-muted";
    }
  }

  $("#signal-status-box").innerHTML = [
    ["Status daemon", sig.ok ? '<span class="pill pill-ok">ONLINE</span>' : `<span class="pill pill-err">${esc(sig.error || "OFFLINE")}</span>`],
    ["Wersja / Tryb", `${esc(sig.about?.version || "?")} / ${esc(sig.about?.mode || "?")}`],
    ["Sparowane konta", sigOn ? esc((sig.accounts || []).map((a) => a.number).join(", ")) : '<span class="muted-note">brak — kliknij QR poniżej</span>'],
  ].map(([k, v]) => `<div class="kv-row"><span class="kv-key">${k}</span><span class="kv-val">${v}</span></div>`).join("");

  if (sig.chat) {
    renderSignalChatPanel(sig.chat);
  } else {
    apiJson("/api/bridges/signal/chat-config").then(renderSignalChatPanel).catch(() => {});
  }

  await Promise.all([
    pollMatrixBridge("whatsapp"),
    pollMatrixBridge("messenger"),
    loadBackfillChatsCatalog(false).catch(() => {}),
  ]);
}

function renderSignalChatPanel(chat) {
  if (!chat) return;
  signalChatOverviewCache = chat;
  const w = chat.worker || {};
  const acctsDetail = Array.isArray(chat.accounts_detail) && chat.accounts_detail.length
    ? chat.accounts_detail
    : (chat.accounts || []).map((n) => ({ number: n, display_name: n, worker_connected: !!w.connected }));
  const connectedCount = acctsDetail.filter((a) => a.worker_connected).length;
  const wPill = $("#signal-worker-pill");
  if (wPill) {
    if (w.connected || connectedCount > 0) {
      const cntLbl = acctsDetail.length > 1 ? ` • ${connectedCount}/${acctsDetail.length} kont` : "";
      wPill.textContent = `🟢 Nasłuchuje na żywo${cntLbl} (odp.: ${w.replies_sent ?? 0})`;
      wPill.className = "pill pill-ok";
    } else if (chat.account) {
      wPill.textContent = `🟡 Konto sparowane • worker uruchamia się`;
      wPill.className = "pill pill-warn";
    } else {
      wPill.textContent = "⚪ Niesparowany";
      wPill.className = "pill pill-muted";
    }
  }

  const howto = $("#signal-howto-box");
  if (howto) {
    if (!chat.account) {
      howto.innerHTML = '<div class="alert alert-warn">Sparuj konto Signal kodem QR poniżej (dla Przemka i/lub Marty), aby uruchomić rozmowy 1:1 i czat grupowy z Alfredem.</div>';
    } else if (chat.topology === "multi_linked_device") {
      const pills = acctsDetail
        .map((a) => `<span class="pill ${a.worker_connected ? "pill-ok" : "pill-warn"}">${esc(a.display_name || a.number)} (${esc(a.number)})</span>`)
        .join(" ");
      howto.innerHTML = `<div class="signal-howto-grid">
        <div class="signal-howto-box">
          <strong>📝 Osobne rozmowy 1:1 i sejfy dla każdego domownika:</strong><br/>
          <div class="mt-4">${pills}</div>
          <div class="mt-4">Każdy ze sparowanych domowników otwiera na swoim telefonie czat <strong>„Notatka dla siebie” (Note to Self)</strong> i pisze bezpośrednio do Alfreda — odpowiedzi i prywatne alerty trafiają wyłącznie do jego własnego sejfu (bez widoczności u drugiego domownika).</div>
        </div>
        <div class="signal-howto-box">
          <strong>👥 Czat grupowy (wspólny kanał domowy):</strong><br/>
          Alfred słucha obu kont równolegle z automatyczną deduplikacją — na wspólnej grupie (np. <strong>Dom (Alfred)</strong>) odpowiada <strong>dokładnie raz</strong> (0 duplikatów) i edytuje tablicę zakupów/wydatków w miejscu. Prywatne pytania zadane na grupie kieruje bezpośrednio do „Notatki dla siebie” pytającego.
        </div>
      </div>`;
    } else if (chat.topology === "linked_device") {
      const ownerName = esc(chat.owner_display_name || chat.owner_person_id || "Domownik");
      const ownerId = String(chat.owner_person_id || "").toLowerCase();
      const phonesMap = chat.resident_phones || {};
      const otherPhones = Object.entries(phonesMap)
        .filter(([uid, ph]) => uid.toLowerCase() !== ownerId && String(ph || "").trim())
        .map(([, ph]) => String(ph).trim());
      const adultsLabel = esc(window.AlfredHousehold?.adultsLabelPlus?.() || "Domownicy");
      howto.innerHTML = `<div class="signal-howto-grid">
        <div class="signal-howto-box">
          <strong>📝 Rozmowa 1:1 z Alfredem (Twój sejf):</strong><br/>
          Sparowano numer (<strong>${esc(chat.account)}</strong> — ${ownerName}) jako <em>Linked Device</em>.<br/>
          Otwórz w Signalu czat <strong>„Notatka dla siebie” (Note to Self)</strong> i po prostu napisz pytanie! Alfred odpowie w tym samym czacie z prefiksem <code>🤖 Alfred:</code> (pełny dostęp do Twojego sejfu lokalnie na Bocianie).<br/>
          <em>W zakładce „Konta i Parowanie” (lub poniżej) możesz również sparować telefon drugiego domownika, aby miał własną prywatną „Notatkę dla siebie” i osobisty sejf!</em>
        </div>
        <div class="signal-howto-box">
          <strong>👥 Czat grupowy (${adultsLabel} + Alfred):</strong><br/>
          Kliknij poniżej <strong>„➕ Utwórz grupę Dom (Alfred)”</strong> (lub włącz Alfreda w istniejącej grupie w tabeli).<br/>
          • W dedykowanej grupie (tryb <strong>Zawsze</strong>) domownicy piszą naturalnie do Alfreda.<br/>
          • W istniejących grupach tryb <strong>Na hasło „Alfred,”</strong> reaguje tylko na wywołanie.<br/>
          • Grupy znajomych są <strong>domyślnie wyłączone (🚫)</strong>. Sejfy nigdy nie wyciekają na grupę!
        </div>
      </div>`;
      const memInp = $("#sig-new-grp-members");
      if (memInp && !memInp.value.trim() && otherPhones.length) memInp.value = otherPhones.join(", ");
    } else {
      howto.innerHTML = `<div class="signal-howto-grid">
        <div class="signal-howto-box">
          <strong>💬 Rozmowa 1:1 (dedykowany numer Alfreda):</strong><br/>
          Domownicy mogą pisać zwykłe wiadomości 1:1 na numer <strong>${esc(chat.account)}</strong> — każdy domownik dostaje swój własny kanał 1:1 i dostęp wyłącznie do własnego sejfu.
        </div>
        <div class="signal-howto-box">
          <strong>👥 Czat grupowy:</strong><br/>
          Dodaj numer <strong>${esc(chat.account)}</strong> do grupy rodzinnej lub utwórz grupę poniżej i wybierz tryb <strong>Zawsze</strong> lub <strong>Na hasło „Alfred,”</strong>.
        </div>
      </div>`;
    }
  }

  const cfg = chat.config || {};
  if ($("#sig-cfg-enabled")) $("#sig-cfg-enabled").checked = cfg.enabled !== false;
  if ($("#sig-cfg-nts")) $("#sig-cfg-nts").checked = cfg.note_to_self_enabled !== false;
  if ($("#sig-cfg-dm-mention")) $("#sig-cfg-dm-mention").checked = cfg.dm_mention_enabled !== false;
  if ($("#sig-cfg-archive")) $("#sig-cfg-archive").checked = cfg.archive_incoming !== false;
  if ($("#sig-cfg-edit-in-place")) $("#sig-cfg-edit-in-place").checked = cfg.edit_in_place_enabled !== false;
  if ($("#sig-cfg-sync-shopping")) $("#sig-cfg-sync-shopping").checked = cfg.sync_shopping_board_enabled !== false;

  const groups = chat.groups || [];
  const effHh = chat.effective_household_group || null;
  const hhSel = $("#sig-cfg-household-group");
  if (hhSel) {
    const curHhCfg = String(cfg.household_group_id || "").trim();
    const resGroups = groups.filter((g) => g.residents_only || (curHhCfg && (g.id === curHhCfg || g.internal_id === curHhCfg)));
    const autoLabel = effHh && effHh.source === "auto"
      ? `✨ Auto (wykryty: ${effHh.name})`
      : "✨ Auto (grupa domowników)";
    const opts = [`<option value="">${esc(autoLabel)}</option>`];
    for (const g of resGroups) {
      opts.push(`<option value="${esc(g.id)}" ${curHhCfg === g.id ? "selected" : ""}>🏠 ${esc(g.name)}${g.residents_only ? "" : " (uwaga: osoby spoza domu)"}</option>`);
    }
    hhSel.innerHTML = opts.join("");
    hhSel.value = curHhCfg;
  }
  const hhPill = $("#sig-household-group-pill");
  if (hhPill) {
    if (effHh) {
      const srcLbl = effHh.source === "config" ? "wybrany" : (effHh.source === "env" ? ".env" : "auto");
      hhPill.textContent = `🏠 ${effHh.name} (${srcLbl})`;
      hhPill.className = "pill pill-ok";
    } else {
      hhPill.textContent = "⚠️ Brak grupy domowej (utwórz poniżej)";
      hhPill.className = "pill pill-warn";
    }
  }
  const gCnt = $("#sig-groups-count-pill");
  if (gCnt) gCnt.textContent = `${groups.length} grup`;

  const tbody = $("#signal-groups-tbody");
  if (tbody) {
    if (!groups.length) {
      tbody.innerHTML = `<tr><td colspan="3" class="muted-note">${chat.groups_error ? esc(chat.groups_error) : "Brak wykrytych grup Signal — utwórz grupę „Dom (Alfred)” poniżej."}</td></tr>`;
    } else {
      tbody.innerHTML = groups.map((g) => {
        const privPill = g.residents_only
          ? '<span class="pill pill-ok">🏠 Tylko domownicy (FAMILY)</span>'
          : `<span class="pill pill-warn">👥 ${g.members_count} osób (GUESTS)</span>`;
        const hhTag = g.is_household_group
          ? ' <span class="pill pill-blue" title="Aktywny kanał domowy dla wspólnych powiadomień i spraw Romka">📣 Kanał domowy</span>'
          : "";
        const memPreview = (g.member_labels || []).slice(0, 4).join(", ") + ((g.member_labels || []).length > 4 ? ` +${g.member_labels.length - 4}` : "");
        return `<tr>
          <td><strong>${esc(g.name)}</strong>${hhTag}<div class="muted-note" style="font-size:10.5px"><code>${esc(g.id.slice(0, 22))}…</code></div></td>
          <td>${privPill}<div class="muted-note mt-4">${esc(memPreview)}</div></td>
          <td>
            <select class="select-sm" data-sig-group-mode="${esc(g.id)}">
              <option value="off" ${g.mode === "off" ? "selected" : ""}>🚫 Wyłączona (ignoruj)</option>
              <option value="archive_only" ${g.mode === "archive_only" ? "selected" : ""}>📥 Tylko archiwizuj</option>
              <option value="mention" ${g.mode === "mention" ? "selected" : ""}>📣 Na hasło „Alfred,”</option>
              <option value="always" ${g.mode === "always" ? "selected" : ""}>💬 Zawsze odpowiadaj</option>
            </select>
          </td>
        </tr>`;
      }).join("");
    }
  }

  // Populate sender selector & target datalist for 1:1 / Group test send
  const sndSel = $("#signal-test-sender");
  if (sndSel) {
    const prevSnd = sndSel.value;
    const sOpts = acctsDetail.length
      ? acctsDetail.map((a) => `<option value="${esc(a.number)}">${esc(a.display_name || a.number)} (${esc(a.number)})</option>`)
      : ['<option value="">Brak sparowanego konta</option>'];
    sndSel.innerHTML = sOpts.join("");
    if (prevSnd && acctsDetail.some((a) => a.number === prevSnd)) sndSel.value = prevSnd;
  }
  const dl = $("#signal-test-targets");
  if (dl) {
    const opts = [];
    const seenT = new Set();
    for (const a of acctsDetail) {
      if (a.number && !seenT.has(a.number)) {
        seenT.add(a.number);
        opts.push(`<option value="${esc(a.number)}">📝 Notatka dla siebie — ${esc(a.display_name || a.number)} (${esc(a.number)})</option>`);
      }
    }
    for (const [k, ph] of Object.entries(chat.resident_phones || {})) {
      if (ph && !seenT.has(ph)) {
        seenT.add(ph);
        opts.push(`<option value="${esc(ph)}">👤 ${esc(k)} (${esc(ph)})</option>`);
      }
    }
    for (const g of groups) {
      opts.push(`<option value="${esc(g.id)}">👥 Grupa: ${esc(g.name)}</option>`);
    }
    dl.innerHTML = opts.join("");
  }
}

function renderBackfillStatus(data) {
  const job = data.job || {};
  const running = !!job.running;
  backfillJobRunning = running;
  const pill = $("#backfill-state-pill");
  const btn = $("#btn-bridges-backfill");
  if (btn) btn.disabled = running;
  const selRunBtn = $("#btn-bf-sel-run-selected");
  if (selRunBtn) selRunBtn.disabled = running || backfillSelectedKeys.size === 0;
  $$("[data-bf-single-key]").forEach((b) => { b.disabled = running; });
  if (pill) {
    if (running) {
      pill.textContent = job.cancel_requested
        ? "⏹️ Zatrzymywanie backfillu…"
        : `⏳ Backfill działa (${job.elapsed_s ?? 0} s)`;
      pill.className = "pill pill-warn";
    } else if (job.status === "cancelled") {
      pill.textContent = `⏹️ Backfill zatrzymany (${job.elapsed_s ?? 0} s)`;
      pill.className = "pill pill-warn";
    } else if (job.status === "done") {
      pill.textContent = `✅ Backfill gotowy (${job.elapsed_s ?? 0} s)`;
      pill.className = "pill pill-ok";
    } else if (job.status === "error") {
      pill.textContent = "❌ Błąd backfillu";
      pill.className = "pill pill-err";
    } else {
      pill.textContent = "Backfill: gotowy";
      pill.className = "pill pill-muted";
    }
  }
  const bfCancelBtn = $("#btn-backfill-cancel");
  if (bfCancelBtn) {
    bfCancelBtn.classList.toggle("hidden", !running);
    bfCancelBtn.disabled = !!job.cancel_requested;
    bfCancelBtn.textContent = job.cancel_requested ? "⏹️ Zatrzymywanie…" : "⏹️ Przerwij";
  }
  const box = $("#bridges-backfill-result");
  if (!box) return;
  if (running) {
    box.innerHTML = `<div class="alert alert-info">⏳ <strong>${esc(job.phase || "Skanuję historię czatów…")}</strong> (czas: ${esc(job.elapsed_s ?? 0)} s)</div>`;
  } else if (job.status === "done" && job.result) {
    const r = job.result;
    const inv = r.invites_accepted?.joined_total ?? 0;
    const daysLbl = r.lookback_days === 0 ? "pełna historia" : `${r.lookback_days ?? "?"} dni`;
    const targetLbl = job.chat_label ? ` • cel: <strong>${esc(job.chat_label)}</strong>` : "";
    const scanned = Array.isArray(r.scanned_chats) ? r.scanned_chats : [];
    const scannedHtml = scanned.length > 0 && scanned.length <= 6
      ? `<div class="muted-note mt-4">${scanned.map((sc) =>
          `• <strong>${esc(sc.chat_name || sc.room_id)}</strong> (${esc(sc.platform)}): +${sc.archived_new ?? 0} nowych, ${sc.duplicates_skipped ?? 0} duplikatów${sc.oldest_ts ? `, od ${fmtDateOnly(sc.oldest_ts)}` : ""}`
        ).join("<br/>")}</div>`
      : "";
    const sigNoteHtml = r.signal?.note
      ? `<div class="muted-note mt-4">ℹ️ ${esc(r.signal.note)}</div>`
      : "";
    box.innerHTML = `<div class="alert alert-ok">
      ✅ Zakończono ${r.force ? "wymuszony " : ""}backfill (okno: <strong>${esc(daysLbl)}</strong>${targetLbl}, ${esc(job.elapsed_s ?? 0)} s)!<br/>
      Przeskanowane czaty: <strong>${r.total_rooms ?? 0}</strong> • Nowe zarchiwizowane wiadomości: <strong>${r.total_archived_new ?? 0}</strong> • Pominięte duplikaty (0 powtórek): <strong>${r.total_duplicates_skipped ?? 0}</strong> • Nowe pokoje: <strong>${inv}</strong>${r.oldest_sent_at ? ` • Najstarsza wiadomość: ${fmtTime(r.oldest_sent_at)}` : ""}.
      ${scannedHtml}${sigNoteHtml}
    </div>`;
  } else if (job.status === "error") {
    box.innerHTML = `<div class="alert alert-err">❌ Błąd backfillu: ${esc(job.error || job.phase)}</div>`;
  }
}

function bfChatKey(c) {
  return `${c.platform}::${c.chat_id}`;
}

function bfPlatformBadgeHtml(plat) {
  const p = String(plat || "").toLowerCase();
  if (p === "whatsapp") return '<span class="pill pill-ok">💚 WhatsApp</span>';
  if (p === "messenger") return '<span class="pill pill-blue">💙 Messenger</span>';
  if (p === "signal") return '<span class="pill pill-purple">💬 Signal</span>';
  return `<span class="pill pill-muted">${esc(plat)}</span>`;
}

function updateBackfillSelBatchBtn() {
  const btn = $("#btn-bf-sel-run-selected");
  if (!btn) return;
  const activeCount = (backfillCatalogAll || []).filter((c) => !c.ignored && backfillSelectedKeys.has(bfChatKey(c))).length;
  btn.textContent = `📥 Backfill zaznaczonych (${activeCount})`;
  btn.disabled = backfillJobRunning || activeCount === 0;
}

async function loadBackfillChatsCatalog(forceRefresh = false) {
  const tbody = $("#bf-sel-tbody");
  if (!tbody) return;
  if (!personsCache.length) await loadPersonsDirectorySilent();
  if (forceRefresh) {
    tbody.innerHTML = '<tr><td colspan="5" class="muted-note">⏳ Odświeżam listę czatów z mostków WhatsApp, Messenger i Signal…</td></tr>';
  }
  const data = await apiJson(`/api/bridges/backfill/chats?refresh=${forceRefresh ? "1" : "0"}`);
  backfillCatalogAll = Array.isArray(data.chats) ? data.chats : [];
  const cnts = data.counts || {};
  if ($("#bf-cnt-all")) $("#bf-cnt-all").textContent = String(backfillCatalogAll.length);
  if ($("#bf-cnt-whatsapp")) $("#bf-cnt-whatsapp").textContent = String(cnts.whatsapp ?? 0);
  if ($("#bf-cnt-messenger")) $("#bf-cnt-messenger").textContent = String(cnts.messenger ?? 0);
  if ($("#bf-cnt-signal")) $("#bf-cnt-signal").textContent = String(cnts.signal ?? 0);

  // Dynamically populate paired owners dropdown
  const ownerSel = $("#bf-sel-owner");
  if (ownerSel) {
    const prevO = ownerSel.value || "";
    const ownersSet = new Set(["przemek", "marta"]);
    for (const c of backfillCatalogAll) {
      for (const o of (c.owners || [c.owner])) {
        const low = String(o || "").trim().toLowerCase();
        if (low) ownersSet.add(low);
      }
    }
    const opts = ['<option value="">🔑 Wszystkie konta</option>'];
    for (const o of Array.from(ownersSet).sort()) {
      const disp = findPersonInCache(o)?.display_name || (o.charAt(0).toUpperCase() + o.slice(1));
      opts.push(`<option value="${esc(o)}">🔑 Konto: ${esc(disp)}</option>`);
    }
    ownerSel.innerHTML = opts.join("");
    if (Array.from(ownerSel.options).some((opt) => opt.value === prevO)) ownerSel.value = prevO;
  }

  populateBackfillGroupAndPersonSelects();
  renderBackfillChatsTable();
}

function populateBackfillGroupAndPersonSelects() {
  const grpSel = $("#bf-sel-group");
  const perSel = $("#bf-sel-person");
  const typeVal = ($("#bf-sel-type")?.value || "all").trim();
  const ownerVal = ($("#bf-sel-owner")?.value || "").trim().toLowerCase();

  // Scope dropdown options to active messenger + owner
  const scoped = (backfillCatalogAll || []).filter((c) => {
    if (backfillSelPlatform && c.platform !== backfillSelPlatform) return false;
    if (ownerVal) {
      const ows = (Array.isArray(c.owners) && c.owners.length ? c.owners : [c.owner]).map((x) => String(x || "").toLowerCase());
      if (!_appMfMatch(ows, ownerVal, { test: (list, tok) => list.includes(tok.toLowerCase()) })) return false;
    }
    return true;
  });

  if (grpSel) {
    const prevG = grpSel.value || "";
    const groups = scoped
      .filter((c) => c.is_group)
      .slice()
      .sort((a, b) => String(a.chat_name || "").localeCompare(String(b.chat_name || ""), "pl"));
    const gOpts = [`<option value="">👥 Wszystkie grupy (${groups.length})…</option>`];
    const platIcon = { whatsapp: "💚", messenger: "💙", signal: "💬" };
    for (const g of groups) {
      const key = bfChatKey(g);
      const cntLbl = g.bridge_msg_count != null ? ` [${g.archived_msg_count}/${g.bridge_msg_count}]` : (g.archived_msg_count ? ` [${g.archived_msg_count}]` : "");
      gOpts.push(`<option value="${esc(key)}">${platIcon[g.platform] || "•"} ${esc(g.chat_name)}${esc(cntLbl)}</option>`);
    }
    grpSel.innerHTML = gOpts.join("");
    grpSel.classList.toggle("hidden", typeVal === "dm");
    if (window.AlfredListKit?.restoreSelectValue) {
      window.AlfredListKit.restoreSelectValue(grpSel, prevG, "");
    } else {
      grpSel.value = Array.from(grpSel.options).some((o) => o.value === prevG) ? prevG : "";
    }
  }

  if (perSel) {
    const prevP = perSel.value || "";
    const byPerson = new Map();
    for (const c of scoped) {
      if (c.is_group) continue;
      const pKey = c.person_id ? `person:${c.person_id}` : `contact:${String(c.chat_name || c.chat_id).trim().toLowerCase()}`;
      if (!byPerson.has(pKey)) {
        byPerson.set(pKey, {
          key: pKey,
          label: c.person_name || c.chat_name || c.chat_id,
          linked: !!c.person_id,
          phone: c.peer_phone || "",
          plats: new Set(),
        });
      }
      byPerson.get(pKey).plats.add(c.platform);
    }
    const persons = Array.from(byPerson.values()).sort((a, b) => {
      if (a.linked !== b.linked) return a.linked ? -1 : 1;
      return String(a.label).localeCompare(String(b.label), "pl");
    });
    const pOpts = [`<option value="">👤 Wszystkie osoby 1:1 (${persons.length})…</option>`];
    const pSym = { whatsapp: "WA", messenger: "MSG", signal: "SIG" };
    for (const p of persons) {
      const plStr = Array.from(p.plats).map((x) => pSym[x] || x).join("/");
      const tag = p.linked ? "👤" : "📞";
      pOpts.push(`<option value="${esc(p.key)}">${tag} ${esc(p.label)} (${plStr})${p.phone ? ` • ${esc(p.phone)}` : ""}</option>`);
    }
    perSel.innerHTML = pOpts.join("");
    perSel.classList.toggle("hidden", typeVal === "group");
    if (window.AlfredListKit?.restoreSelectValue) {
      window.AlfredListKit.restoreSelectValue(perSel, prevP, "");
    } else {
      perSel.value = Array.from(perSel.options).some((o) => o.value === prevP) ? prevP : "";
    }
  }
}

function renderBackfillChatsTable() {
  const tbody = $("#bf-sel-tbody");
  if (!tbody) return;
  const typeVal = ($("#bf-sel-type")?.value || "all").trim();
  const grpVal = ($("#bf-sel-group")?.value || "").trim();
  const perVal = ($("#bf-sel-person")?.value || "").trim();
  const ownerVal = ($("#bf-sel-owner")?.value || "").trim().toLowerCase();
  const q = ($("#bf-sel-q")?.value || "").trim().toLowerCase();
  const hideIgnored = !!$("#bf-sel-hide-ignored")?.checked;

  // Sync platform pill highlight
  $$("#bf-sel-platform-pills [data-bf-plat]").forEach((btn) => {
    const p = btn.getAttribute("data-bf-plat") || "";
    btn.classList.toggle("btn-primary", p === backfillSelPlatform);
  });

  backfillCatalogFiltered = (backfillCatalogAll || []).filter((c) => {
    if (hideIgnored && c.ignored) return false;
    if (backfillSelPlatform && c.platform !== backfillSelPlatform) return false;
    if (typeVal === "group" && !c.is_group) return false;
    if (typeVal === "dm" && c.is_group) return false;
    if (ownerVal) {
      const ows = (Array.isArray(c.owners) && c.owners.length ? c.owners : [c.owner]).map((x) => String(x || "").toLowerCase());
      if (!_appMfMatch(ows, ownerVal, { test: (list, tok) => list.includes(tok.toLowerCase()) })) return false;
    }
    if (grpVal && typeVal !== "dm") {
      if (!c.is_group || !_appMfMatch(bfChatKey(c), grpVal)) return false;
    }
    if (perVal && typeVal !== "group") {
      if (c.is_group) return false;
      const pKey = c.person_id ? `person:${c.person_id}` : `contact:${String(c.chat_name || c.chat_id).trim().toLowerCase()}`;
      if (!_appMfMatch(pKey, perVal)) return false;
    }
    if (q) {
      const hay = [
        c.chat_name, c.raw_name, c.person_name, c.person_id,
        c.peer_phone, c.participants_preview, c.chat_id, c.remote_id,
      ].map((v) => String(v || "")).join(" ").toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  const grpCnt = backfillCatalogFiltered.filter((c) => c.is_group).length;
  const dmCnt = backfillCatalogFiltered.length - grpCnt;
  const sumEl = $("#bf-sel-summary");
  if (sumEl) {
    sumEl.textContent = `${backfillCatalogFiltered.length} z ${backfillCatalogAll.length} czatów (👥 grupy: ${grpCnt} • 👤 1:1: ${dmCnt})`;
  }

  // Keep only visible selections or let user keep explicit checks across filters
  const chkAll = $("#bf-sel-chk-all");
  if (chkAll) {
    chkAll.checked = backfillCatalogFiltered.length > 0 && backfillCatalogFiltered.every((c) => backfillSelectedKeys.has(bfChatKey(c)));
  }

  tbody.innerHTML = backfillCatalogFiltered.map((c) => {
    const key = bfChatKey(c);
    const checked = backfillSelectedKeys.has(key) ? "checked" : "";
    const titleHtml = c.is_group
      ? `<strong>👥 ${esc(c.chat_name)}</strong>`
      : (c.person_id
        ? personLinkPillHtml(c.person_id, { label: c.person_name || c.chat_name })
        : `<strong>👤 ${esc(c.chat_name)}</strong>`);
    const subParts = [];
    if (!c.is_group && c.peer_phone && !String(c.chat_name || "").includes(c.peer_phone)) {
      subParts.push(`📞 ${esc(c.peer_phone)}`);
    }
    if (c.is_group && c.participants_preview && !String(c.chat_name || "").startsWith("Grupa:")) {
      subParts.push(`uczestnicy: ${esc(c.participants_preview.slice(0, 90))}`);
    }
    const scopeBadge = scopePillHtml(c.scope);
    const ownersArr = Array.isArray(c.owners) && c.owners.length ? c.owners : [c.owner].filter(Boolean);
    const ownerBadges = ownersArr.map((o) => personLinkPillHtml(o)).join(" ");

    let histHtml = "";
    if (c.platform === "signal") {
      histHtml = `<div>Baza: <strong>${c.archived_msg_count ?? 0}</strong> wiad.</div>
        <div class="muted-note">kolejka signal-api (Linked Device)</div>`;
    } else {
      const bCnt = c.bridge_msg_count ?? 0;
      const aCnt = c.archived_msg_count ?? 0;
      const miss = Math.max(0, Number(c.missing_estimate ?? (bCnt - aCnt)));
      const statusBadge = miss > 0
        ? `<span class="pill pill-warn" title="Szacowana liczba wiadomości w mostku nieobecnych jeszcze w bazie Alfreda">📥 ~${miss} do pobrania</span>`
        : (bCnt > 0 ? `<span class="pill pill-ok">✅ ${aCnt}/${bCnt}</span>` : `<span class="pill pill-muted">0 w mostku</span>`);
      const oldD = c.bridge_oldest_at || c.archived_oldest_at;
      const newD = c.bridge_newest_at || c.archived_newest_at;
      const rangeLine = oldD
        ? `<div class="muted-note mt-4">${fmtDateOnly(oldD)}${newD && isoDayKey(newD) !== isoDayKey(oldD) ? ` → ${fmtDateOnly(newD)}` : ""}</div>`
        : "";
      histHtml = `<div>Mostek: <strong>${bCnt}</strong> • Baza: <strong>${aCnt}</strong> ${statusBadge}</div>${rangeLine}`;
    }

    const threadBtn = (c.archived_msg_count ?? 0) > 0
      ? `<button type="button" class="btn btn-secondary btn-xs" data-open-chat-thread="${esc(c.platform)}" data-chat-id="${esc(c.chat_id)}" data-chat-name="${esc(c.chat_name)}" title="Podgląd zarchiwizowanego wątku">💬</button>`
      : "";
    const ignBadge = c.ignored
      ? ' <span class="pill pill-err" title="Ten czat jest ignorowany (wyłączony z synchronizacji i backfillu)">🚫 Ignorowany</span>'
      : "";
    const ignBtn = c.ignored
      ? `<button type="button" class="btn btn-secondary btn-xs" data-unignore-plat="${esc(c.platform)}" data-unignore-id="${esc(c.chat_id)}" data-unignore-name="${esc(c.chat_name)}" title="Przestań ignorować ten czat">✅ Przywróć</button>`
      : `<button type="button" class="btn btn-danger btn-xs" data-bf-ignore-key="${esc(key)}" title="Ignoruj ten czat (z opcją usunięcia z bazy i pamięci)">🚫 Ignoruj</button>`;

    return `<tr${c.ignored ? ' style="opacity:0.7"' : ""}>
      <td><input type="checkbox" class="bf-sel-chk" value="${esc(key)}" ${checked} /></td>
      <td>
        <div>${titleHtml} ${scopeBadge}${ignBadge}</div>
        ${subParts.length ? `<div class="muted-note mt-4">${subParts.join(" • ")}</div>` : ""}
      </td>
      <td>
        <div class="dbg-pills">${bfPlatformBadgeHtml(c.platform)} <span class="pill pill-muted">${c.is_group ? "Grupowy" : "1:1"}</span></div>
        <div class="muted-note mt-4">konto: ${ownerBadges || esc(c.owner || "—")}</div>
      </td>
      <td>${histHtml}</td>
      <td>
        <div class="btn-row">
          <button type="button" class="btn btn-primary btn-xs" data-bf-single-key="${esc(key)}" ${(backfillJobRunning || c.ignored) ? "disabled" : ""} title="${c.ignored ? "Czat ignorowany — przywróć go, aby zrobić backfill" : "Uruchom backfill tylko dla tego czatu (0 duplikatów)"}">📥 Backfill</button>
          ${threadBtn}
          ${ignBtn}
        </div>
      </td>
    </tr>`;
  }).join("") || `<tr><td colspan="5" class="muted-note">${debugModeEnabled ? "Brak czatów pasujących do wybranych filtrów." : "Brak wspólnych czatów HOUSEHOLD dla wybranych filtrów (czaty z sejfów osobistych są widoczne w trybie Debug)."}</td></tr>`;

  updateBackfillSelBatchBtn();
}

async function runSelectiveBackfill(chats) {
  if (!Array.isArray(chats) || !chats.length) {
    showToast("Wybierz przynajmniej jeden czat do backfillu", true);
    return;
  }
  const days = Number($("#bf-sel-days")?.value ?? $("#bf-days")?.value ?? 90);
  const force = $("#bf-sel-force") ? !!$("#bf-sel-force").checked : true;
  const plats = Array.from(new Set(chats.map((c) => c.platform).filter(Boolean)));
  const roomIds = Array.from(new Set(chats.filter((c) => c.room_id || String(c.chat_id || "").startsWith("!")).map((c) => c.room_id || c.chat_id)));
  const signalIds = Array.from(new Set(chats.filter((c) => c.platform === "signal").map((c) => c.chat_id)));
  const allOwners = new Set();
  for (const c of chats) {
    for (const o of (Array.isArray(c.owners) && c.owners.length ? c.owners : [c.owner])) {
      if (o) allOwners.add(String(o).toLowerCase());
    }
  }
  const account = allOwners.size === 1 ? Array.from(allOwners)[0] : "all";
  const chatLabel = chats.length === 1
    ? `${chats[0].chat_name} (${chats[0].platform}, ${chats[0].is_group ? "grupowy" : "1:1"})`
    : `${chats.length} wybranych czatów (${plats.join(", ")})`;

  const data = await apiJson("/api/bridges/backfill", {
    method: "POST",
    body: JSON.stringify({
      async: true,
      lookback_days: days,
      force,
      platforms: plats,
      account,
      room_ids: roomIds,
      chat_ids: signalIds,
      chat_label: chatLabel,
      max_pages_per_room: force || days === 0 || days >= 180 ? 80 : 30,
    }),
  });
  renderBackfillStatus(data);
  if (data.job?.running && !backfillPollTimer) {
    backfillPollTimer = setInterval(() => {
      if (!document.hidden && !backfillPollInFlight) loadBackfillStatus();
    }, 2500);
  }
  $("#bridges-backfill-result")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  showToast(`Uruchomiono backfill: ${chatLabel}`);
}

async function loadBackfillStatus() {
  if (backfillPollInFlight) return;
  backfillPollInFlight = true;
  try {
    const data = await apiJson("/api/bridges/backfill/status");
    const wasRunning = !!backfillPollTimer;
    renderBackfillStatus(data);
    if (data.job?.running) {
      if (!backfillPollTimer) {
        backfillPollTimer = setInterval(() => {
          if (!document.hidden && !backfillPollInFlight) loadBackfillStatus();
        }, 2500);
      }
    } else if (wasRunning) {
      clearInterval(backfillPollTimer);
      backfillPollTimer = null;
      if (data.job?.status === "done") {
        showToast(`Backfill zakończony: +${data.job.result?.total_archived_new ?? 0} nowych, 0 duplikatów`);
        if (activeTab === "bridges") await loadBridgesTab();
      } else if (data.job?.status === "error") {
        showToast(`Błąd backfillu: ${data.job.error}`, true);
      }
    }
  } catch {
    if (backfillPollTimer) { clearInterval(backfillPollTimer); backfillPollTimer = null; }
  } finally {
    backfillPollInFlight = false;
  }
}

async function runBridgesBackfill(override = null) {
  const days = override && override.lookback_days !== undefined
    ? Number(override.lookback_days)
    : Number($("#bf-days")?.value ?? 90);
  const force = override && override.force !== undefined
    ? !!override.force
    : !!$("#bf-force")?.checked;
  const applyCfg = override && override.apply_bridge_config !== undefined
    ? !!override.apply_bridge_config
    : !!$("#bf-apply-cfg")?.checked;
  const account = override && override.account !== undefined
    ? String(override.account)
    : String($("#bf-account")?.value || "all");
  const chatFilter = override && override.chat_filter !== undefined
    ? String(override.chat_filter)
    : ($("#bf-chat-filter")?.value || "").trim();
  const chatType = override && override.chat_type !== undefined
    ? String(override.chat_type)
    : ($("#bf-chat-type")?.value || "all");
  const platforms = override && Array.isArray(override.platforms)
    ? override.platforms
    : $$(".bf-platform:checked").map((el) => el.value);
  if (!platforms.length) {
    showToast("Zaznacz przynajmniej jedną platformę (WhatsApp / Messenger / Signal)", true);
    return;
  }
  const data = await apiJson("/api/bridges/backfill", {
    method: "POST",
    body: JSON.stringify({
      async: true,
      lookback_days: days,
      force,
      platforms,
      account,
      chat_filter: chatFilter,
      chat_type: chatType,
      apply_bridge_config: applyCfg,
      max_pages_per_room: force || days === 0 || days >= 180 ? 60 : 20,
    }),
  });
  renderBackfillStatus(data);
  if (data.job?.running && !backfillPollTimer) {
    backfillPollTimer = setInterval(() => {
      if (!document.hidden && !backfillPollInFlight) loadBackfillStatus();
    }, 2500);
  }
  const acctTxt = account && account !== "all" ? ` • ${account}` : "";
  showToast(`Uruchomiono ${force ? "wymuszony " : ""}backfill (${days === 0 ? "pełna historia" : days + " dni"}${acctTxt})`);
}

async function runBridgesCompress() {
  const btn = $("#btn-bridges-compress");
  btn.disabled = true;
  $("#bridges-backfill-result").innerHTML = '<div class="alert alert-info">🧠 Kompresuję kolejne wątki czatów (do 4 wątków na klik; reszta leci też automatycznie co godzinę i w nocy) przez lokalną Gemmę-4-12B do L2 (pgvector) oraz L3 + KG…</div>';
  try {
    const res = await apiJson("/api/bridges/compress", {
      method: "POST",
      body: JSON.stringify({ max_batches: 4, run_l3: true }),
    });
    const l3 = res.l3 || {};
    $("#bridges-backfill-result").innerHTML = `<div class="alert alert-ok">
      Gotowe! Przetworzone wątki: <strong>${res.batches_processed ?? 0}</strong> • Skompresowane wiadomości: <strong>${res.messages_compressed ?? 0}</strong> • Nowe wątki L2 (1024-dim): <strong>${res.l2_sessions_created ?? 0}</strong> • Nowe fakty L3: <strong>${l3.new_facts ?? 0}</strong> • Encje/Relacje KG: <strong>${l3.entities ?? 0}/${l3.relations ?? 0}</strong> • Pozostało do kompresji: <strong>${res.remaining_uncompressed ?? 0}</strong>.
    </div>`;
    showToast(`Skompresowano ${res.messages_compressed ?? 0} wiad. → ${res.l2_sessions_created ?? 0} L2, ${l3.new_facts ?? 0} L3`);
    await loadBridgesTab();
  } finally {
    btn.disabled = false;
  }
}

const stagedFileImports = {
  messenger: null, // { staging_id, filename, chats, selectedKeys: Set, perChatDates: {}, filterQ, filterType }
  whatsapp: null,
};

function _importUiPrefix(plat) {
  return plat === "messenger" ? "fb" : "wa";
}

function _updateStagedImportButton(plat) {
  const pfx = _importUiPrefix(plat);
  const st = stagedFileImports[plat];
  const btn = $(`#btn-${pfx}-import`);
  const badge = $(`#${pfx}-staged-sel-count`);
  if (!st) {
    if (btn) btn.textContent = plat === "messenger" ? "📥 Importuj archiwum Messengera" : "📥 Importuj eksport WhatsApp";
    return;
  }
  const selChats = (st.chats || []).filter((c) => st.selectedKeys.has(c.chat_key));
  const msgSum = selChats.reduce((acc, c) => acc + Number(c.messages_count || 0), 0);
  if (badge) badge.textContent = `Zaznaczono: ${selChats.length}/${(st.chats || []).length} czatów (~${msgSum} wiad.)`;
  if (btn) {
    btn.textContent = selChats.length
      ? `📥 Importuj zaznaczone czaty (${selChats.length})`
      : "📥 Zaznacz przynajmniej 1 czat powyżej";
  }
}

function renderStagedChatPicker(plat) {
  const pfx = _importUiPrefix(plat);
  const box = $(`#${pfx}-import-preview`);
  if (!box) return;
  const st = stagedFileImports[plat];
  if (!st) {
    box.innerHTML = "";
    _updateStagedImportButton(plat);
    return;
  }

  const q = (st.filterQ || "").trim().toLowerCase();
  const fType = st.filterType || "all";
  const allChats = st.chats || [];
  const visible = allChats.filter((c) => {
    if (fType === "group" && !c.is_group) return false;
    if (fType === "dm" && c.is_group) return false;
    if (q) {
      const hay = `${c.title || ""} ${(c.participants || []).join(" ")} ${c.auto_scope || ""}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  const spanAll = st.oldest_sent_at && st.newest_sent_at
    ? `${fmtDateOnly(st.oldest_sent_at)} → ${fmtDateOnly(st.newest_sent_at)}`
    : "—";

  const existingChats = st.existing_chats || [];
  const personsCatalog = st.persons_catalog || [];

  const rowsHtml = visible.length
    ? visible.map((c) => {
        const checked = st.selectedKeys.has(c.chat_key);
        const per = st.perChatDates[c.chat_key] || {};
        const tgt = st.perChatTargets[c.chat_key] || { mode: "auto", person_ids: [], chat_name: "" };
        const curSelVal =
          tgt.mode === "existing"
            ? `existing:${tgt.canonical_chat_id || ""}`
            : tgt.mode === "person"
            ? `person:${(tgt.person_ids && tgt.person_ids[0]) || ""}`
            : tgt.mode === "persons"
            ? "persons_multi"
            : "auto";
        const span = c.oldest && c.newest ? `${fmtDateOnly(c.oldest)} → ${fmtDateOnly(c.newest)}` : "—";
        const typeTag = c.is_group ? '<span class="pill pill-purple" style="font-size:10px;padding:1px 5px">👥 Grupa</span>' : '<span class="pill pill-muted" style="font-size:10px;padding:1px 5px">👤 1:1</span>';
        const scopeTag = scopePillHtml(c.auto_scope || "HOUSEHOLD");
        const liveTag = c.merged_into_live ? ' <span class="pill pill-ok" style="font-size:10px;padding:1px 5px">🔗 na żywo</span>' : "";
        const ignTag = c.ignored ? ' <span class="pill pill-warn" style="font-size:10px;padding:1px 5px">🚫 ignorowany</span>' : "";
        const photosTag = c.photos_count > 0 ? ` • 🖼️ ${c.photos_count}` : "";
        const partsPrev = (c.participants || []).slice(0, 4).join(", ") + ((c.participants_count || 0) > 4 ? ` (+${c.participants_count - 4})` : "");
        const ckAttr = esc(c.chat_key);

        const existingOpts = existingChats
          .map((ec) => {
            const val = `existing:${ec.canonical_chat_id || ec.chat_id}`;
            const lbl = `${ec.is_group ? "👥" : "👤"} ${ec.chat_name} (${ec.messages_count || 0} wiad. • ${ec.scope || "HOUSEHOLD"})`;
            return `<option value="${esc(val)}" ${curSelVal === val ? "selected" : ""}>${esc(lbl)}</option>`;
          })
          .join("");
        const personOpts = personsCatalog
          .map((p) => {
            const val = `person:${p.person_id}`;
            const lbl = `👤 ${p.display_name}${p.role ? ` (${p.role})` : ""}`;
            return `<option value="${esc(val)}" ${curSelVal === val ? "selected" : ""}>${esc(lbl)}</option>`;
          })
          .join("");
        const multiHtml =
          curSelVal === "persons_multi"
            ? `<div class="mt-4" style="padding:6px;border:1px solid var(--border);border-radius:6px;background:rgba(15,23,42,.5)">
                <div style="display:flex;flex-wrap:wrap;gap:4px">
                  ${personsCatalog
                    .map((p) => {
                      const on = (tgt.person_ids || []).includes(p.person_id);
                      return `<label class="chk" style="font-size:11px;margin:0"><input type="checkbox" class="staged-chat-person-cb" data-plat="${plat}" data-ckey="${ckAttr}" value="${esc(p.person_id)}" ${on ? "checked" : ""} /> ${esc(p.display_name)}</label>`;
                    })
                    .join("")}
                </div>
                <input type="text" class="select-sm staged-chat-custom-name mt-4" data-plat="${plat}" data-ckey="${ckAttr}" value="${esc(tgt.chat_name || "")}" placeholder="Opcjonalna nazwa grupy…" style="width:100%;font-size:11px;padding:2px 6px" />
              </div>`
            : "";

        return `<tr style="${checked ? "" : "opacity:.6"}">
          <td style="width:28px;text-align:center"><input type="checkbox" class="staged-chat-cb" data-plat="${plat}" data-ckey="${ckAttr}" ${checked ? "checked" : ""} /></td>
          <td>
            <div style="font-weight:600">${esc(c.title)} ${typeTag} ${scopeTag}${liveTag}${ignTag}</div>
            ${partsPrev ? `<div class="muted-note" style="font-size:11px">${esc(partsPrev)}</div>` : ""}
          </td>
          <td>
            <select class="select-sm staged-chat-target" data-plat="${plat}" data-ckey="${ckAttr}" style="max-width:230px;font-size:11.5px" title="Wybierz istniejący czat do scalenia albo osoby z Katalogu osób">
              <option value="auto" ${curSelVal === "auto" ? "selected" : ""}>✨ Auto (wg pliku / wykrycia)</option>
              ${existingOpts ? `<optgroup label="🔗 Połącz z istniejącym czatem">${existingOpts}</optgroup>` : ""}
              ${personOpts ? `<optgroup label="👤 Nowy czat 1:1 — osoba z Katalogu">${personOpts}</optgroup>` : ""}
              ${personsCatalog.length ? `<optgroup label="👥 Nowa grupa — kilka osób"><option value="persons_multi" ${curSelVal === "persons_multi" ? "selected" : ""}>👥 Wybierz kilka osób z Katalogu…</option></optgroup>` : ""}
            </select>
            ${multiHtml}
          </td>
          <td style="white-space:nowrap"><strong>${c.messages_count ?? 0}</strong>${photosTag}</td>
          <td style="white-space:nowrap;font-size:12px">${esc(span)}</td>
          <td style="white-space:nowrap">
            <div style="display:inline-flex;gap:4px;align-items:center">
              <input type="date" class="select-sm staged-chat-df" data-plat="${plat}" data-ckey="${ckAttr}" value="${esc(per.date_from || "")}" title="Opcjonalna data Od tylko dla tego czatu (puste = zakres globalny)" style="width:126px;font-size:11px;padding:2px 4px" />
              <span class="muted-note">–</span>
              <input type="date" class="select-sm staged-chat-dt" data-plat="${plat}" data-ckey="${ckAttr}" value="${esc(per.date_to || "")}" title="Opcjonalna data Do tylko dla tego czatu (puste = zakres globalny)" style="width:126px;font-size:11px;padding:2px 4px" />
            </div>
          </td>
        </tr>`;
      }).join("")
    : `<tr><td colspan="6" class="muted-note">Brak czatów pasujących do filtra.</td></tr>`;

  box.innerHTML = `<div class="subcard" style="border:1px solid var(--accent);padding:12px">
    <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
      <div>
        <strong>📋 Wybierz czaty i zakres dat z pliku: <code>${esc(st.filename)}</code></strong>
        <div class="dbg-pills mt-4">
          <span class="pill pill-blue">💬 Czatów w pliku: ${allChats.length}</span>
          <span class="pill pill-muted">✉️ Wiadomości: ${st.total_messages ?? 0}</span>
          <span class="pill pill-muted">📅 Zakres pliku: ${esc(spanAll)}</span>
          <span class="pill pill-ok" id="${pfx}-staged-sel-count"></span>
        </div>
      </div>
      <button type="button" class="btn btn-secondary btn-sm" data-staged-discard="${plat}">✕ Wyczyść wczytany plik</button>
    </div>

    <div class="btn-row mt-8" style="flex-wrap:wrap;gap:6px;align-items:center">
      <input type="text" class="staged-filter-q" data-plat="${plat}" value="${esc(st.filterQ || "")}" placeholder="🔎 Szukaj czatu lub uczestnika…" style="flex:1;min-width:190px" />
      <select class="select-sm staged-filter-type" data-plat="${plat}">
        <option value="all" ${fType === "all" ? "selected" : ""}>Wszystkie (${allChats.length})</option>
        <option value="dm" ${fType === "dm" ? "selected" : ""}>👤 Tylko 1:1</option>
        <option value="group" ${fType === "group" ? "selected" : ""}>👥 Tylko grupy</option>
      </select>
      <button type="button" class="btn btn-secondary btn-sm" data-staged-sel="all" data-plat="${plat}">✅ Zaznacz widoczne</button>
      <button type="button" class="btn btn-secondary btn-sm" data-staged-sel="none" data-plat="${plat}">☐ Odznacz wszystkie</button>
      <button type="button" class="btn btn-secondary btn-sm" data-staged-sel="household" data-plat="${plat}">🏠 Tylko HOUSEHOLD</button>
    </div>

    <div class="table-wrap mt-8" style="max-height:340px;overflow-y:auto">
      <table>
        <thead>
          <tr>
            <th style="width:28px"></th>
            <th>Czat / Uczestnicy / Zakres</th>
            <th>Docelowy czat / Osoby</th>
            <th>Wiad.</th>
            <th>Zakres w pliku</th>
            <th>Własne daty Od–Do (opcj.)</th>
          </tr>
        </thead>
        <tbody>${rowsHtml}</tbody>
      </table>
    </div>
    <div class="muted-note mt-4" style="font-size:11px">💡 Puste pola „Własne daty” używają globalnego zakresu czasowego z formularza powyżej. Możesz ustawić osobne daty dla wybranych czatów lub zaimportować kolejną porcję z tego samego pliku bez ponownego wgrywania.</div>
  </div>`;
  _updateStagedImportButton(plat);
}

async function previewChatImportFile(plat) {
  const pfx = _importUiPrefix(plat);
  const fileInp = $(`#${pfx}-import-file`);
  const files = fileInp?.files ? Array.from(fileInp.files) : [];
  if (!files.length) {
    showToast("Najpierw wybierz plik eksportu", true);
    return;
  }
  const box = $(`#${pfx}-import-preview`);
  const owner = $(`#${pfx}-import-owner`)?.value || "przemek";
  const scope = $(`#${pfx}-import-scope`)?.value || "";
  const chatName = plat === "whatsapp" ? ($(`#wa-import-chat-name`)?.value || "").trim() : "";

  if (stagedFileImports[plat]?.staging_id) {
    apiJson("/api/bridges/import-staged/discard", {
      method: "POST",
      body: JSON.stringify({ staging_id: stagedFileImports[plat].staging_id }),
    }).catch(() => {});
  }

  const mb = (files.reduce((a, f) => a + (f.size || 0), 0) / (1024 * 1024)).toFixed(1);
  if (box) box.innerHTML = `<div class="alert alert-info">🔍 Analizuję zawartość pliku (${files.length} plik(i), ${mb} MB)… Bez zapisu do bazy.</div>`;

  let r;
  if (files.length === 1) {
    const file = files[0];
    const qs = new URLSearchParams({
      filename: file.name || (plat === "messenger" ? "messenger.zip" : "chat.txt"),
      owner_user_id: owner,
      scope,
      chat_name: chatName,
    });
    const resp = await fetch(`/api/bridges/${plat}/preview-file?${qs.toString()}`, {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream" },
      body: file,
    });
    r = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(r.error || `HTTP ${resp.status}`);
  } else {
    const encoded = [];
    for (const f of files) {
      encoded.push({ filename: f.name || "message_1.json", text: await f.text() });
    }
    r = await apiJson(`/api/bridges/${plat}/preview`, {
      method: "POST",
      body: JSON.stringify({ files: encoded, owner_user_id: owner, scope }),
    });
  }

  const defaultSelected = new Set((r.chats || []).filter((c) => !c.ignored).map((c) => c.chat_key));
  const defaultTargets = {};
  for (const c of r.chats || []) {
    if (c.matched_canonical_chat_id) {
      const hit = (r.existing_chats || []).find(
        (ec) => (ec.canonical_chat_id || ec.chat_id) === c.matched_canonical_chat_id
      );
      if (hit) {
        defaultTargets[c.chat_key] = {
          mode: "existing",
          canonical_chat_id: hit.canonical_chat_id || hit.chat_id,
          chat_id: hit.room_id || hit.chat_id,
          room_id: hit.room_id || "",
          chat_name: hit.chat_name || c.title,
          is_group: !!hit.is_group,
          scope: hit.scope || c.auto_scope || "HOUSEHOLD",
          person_ids: [],
        };
      }
    }
  }
  stagedFileImports[plat] = {
    ...r,
    selectedKeys: defaultSelected,
    perChatDates: {},
    perChatTargets: defaultTargets,
    filterQ: "",
    filterType: "all",
  };
  renderStagedChatPicker(plat);
  showToast(`Znaleziono ${r.chats_total ?? 0} czatów (${r.total_messages ?? 0} wiadomości) — wybierz, co zaimportować`);
}

function _collectPerChatDateRanges(st) {
  const out = {};
  for (const [ck, rng] of Object.entries(st?.perChatDates || {})) {
    if (st.selectedKeys.has(ck) && (rng?.date_from || rng?.date_to)) {
      out[ck] = { date_from: rng.date_from || "", date_to: rng.date_to || "" };
    }
  }
  return out;
}

function _collectPerChatTargets(st) {
  const out = {};
  for (const [ck, tgt] of Object.entries(st?.perChatTargets || {})) {
    if (st.selectedKeys.has(ck) && tgt && tgt.mode && tgt.mode !== "auto") {
      out[ck] = tgt;
    }
  }
  return out;
}

async function runWhatsAppImport(e) {
  e.preventDefault();
  const st = stagedFileImports.whatsapp;
  const fileInp = $("#wa-import-file");
  const file = fileInp?.files && fileInp.files[0];
  if (!st && !file) { showToast("Wybierz plik .txt lub .zip z eksportem WhatsApp", true); return; }
  if (st && st.selectedKeys.size === 0) {
    showToast("Zaznacz przynajmniej jeden czat na liście podglądu", true);
    return;
  }
  const btn = $("#btn-wa-import");
  const owner = $("#wa-import-owner")?.value || "przemek";
  const scope = $("#wa-import-scope")?.value || "";
  const chatName = ($("#wa-import-chat-name")?.value || "").trim();
  const dateFrom = ($("#wa-import-date-from")?.value || "").trim();
  const dateTo = ($("#wa-import-date-to")?.value || "").trim();
  const lookbackDays = (dateFrom || dateTo) ? 0 : Number($("#wa-import-days")?.value ?? 0);

  btn.disabled = true;
  $("#wa-import-result").innerHTML = '<div class="alert alert-info">⏳ Importuję wybrane czaty WhatsApp…</div>';
  boostJobsPolling();
  try {
    let r;
    if (st?.staging_id) {
      r = await apiJson("/api/bridges/whatsapp/import-staged", {
        method: "POST",
        body: JSON.stringify({
          staging_id: st.staging_id,
          selected_chat_keys: Array.from(st.selectedKeys),
          chat_date_ranges: _collectPerChatDateRanges(st),
          chat_targets: _collectPerChatTargets(st),
          chat_name: chatName,
          owner_user_id: owner,
          scope,
          lookback_days: lookbackDays,
          date_from: dateFrom,
          date_to: dateTo,
        }),
      });
    } else {
      const b64 = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => {
          const res = String(reader.result || "");
          const idx = res.indexOf(",");
          resolve(idx >= 0 ? res.slice(idx + 1) : res);
        };
        reader.onerror = () => reject(new Error("Nie udało się odczytać pliku"));
        reader.readAsDataURL(file);
      });
      r = await apiJson("/api/bridges/whatsapp/import", {
        method: "POST",
        body: JSON.stringify({
          filename: file.name,
          file_b64: b64,
          chat_name: chatName,
          owner_user_id: owner,
          scope,
          lookback_days: lookbackDays,
          date_from: dateFrom,
          date_to: dateTo,
        }),
      });
    }
    const dateNote = r.filtered_by_date ? ` • poza zakresem dat: ${r.filtered_by_date}` : "";
    const spanAll = r.oldest_sent_at && r.newest_sent_at
      ? ` • okres: <strong>${fmtDateOnly(r.oldest_sent_at)} → ${fmtDateOnly(r.newest_sent_at)}</strong>`
      : "";
    $("#wa-import-result").innerHTML = `<div class="alert alert-ok">
      ✅ Zaimportowano czaty: <strong>${esc((r.chats || []).join(", ") || "—")}</strong> — w zakresie: ${r.parsed}, zapisano nowych: <strong>${r.saved_new}</strong> (duplikaty: ${r.duplicates_skipped})${dateNote}${spanAll}.
    </div>`;
    showToast(`Zaimportowano ${r.saved_new} wiadomości WhatsApp`);
    await loadBridgesTab();
  } catch (err) {
    $("#wa-import-result").innerHTML = `<div class="alert alert-err">❌ Błąd importu WhatsApp: ${esc(err.message)}</div>`;
    throw err;
  } finally {
    btn.disabled = false;
    setTimeout(() => pollActiveJobsNow(), 180);
  }
}

async function runMessengerImport(e) {
  e.preventDefault();
  const st = stagedFileImports.messenger;
  const fileInp = $("#fb-import-file");
  const files = fileInp?.files ? Array.from(fileInp.files) : [];
  if (!st && !files.length) {
    showToast("Wybierz plik .zip lub .json z eksportem Facebook / Messenger", true);
    return;
  }
  if (st && st.selectedKeys.size === 0) {
    showToast("Zaznacz przynajmniej jeden czat na liście podglądu", true);
    return;
  }
  const btn = $("#btn-fb-import");
  const resBox = $("#fb-import-result");
  const owner = $("#fb-import-owner")?.value || "przemek";
  const scope = $("#fb-import-scope")?.value || "";
  const chatFilter = ($("#fb-import-chat-filter")?.value || "").trim();
  const dateFrom = ($("#fb-import-date-from")?.value || "").trim();
  const dateTo = ($("#fb-import-date-to")?.value || "").trim();
  const lookbackDays = (dateFrom || dateTo) ? 0 : Number($("#fb-import-days")?.value ?? 0);

  if (btn) btn.disabled = true;
  if (resBox) {
    const label = st
      ? `${st.selectedKeys.size} zaznaczonych czatów z <code>${esc(st.filename)}</code>`
      : `${files.length} plik(i)`;
    resBox.innerHTML = `<div class="alert alert-info">⏳ Importuję archiwum Messengera (${label})… Postęp widoczny także w <strong>⚙️ Zadania w tle</strong>.</div>`;
  }
  boostJobsPolling();
  try {
    let r;
    if (st?.staging_id) {
      r = await apiJson("/api/bridges/messenger/import-staged", {
        method: "POST",
        body: JSON.stringify({
          staging_id: st.staging_id,
          selected_chat_keys: Array.from(st.selectedKeys),
          chat_date_ranges: _collectPerChatDateRanges(st),
          chat_targets: _collectPerChatTargets(st),
          chat_filter: chatFilter,
          owner_user_id: owner,
          scope,
          lookback_days: lookbackDays,
          date_from: dateFrom,
          date_to: dateTo,
        }),
      });
    } else if (files.length === 1) {
      const file = files[0];
      const qs = new URLSearchParams({
        filename: file.name || "messenger.zip",
        owner_user_id: owner,
        scope,
        chat_filter: chatFilter,
        lookback_days: String(lookbackDays),
        date_from: dateFrom,
        date_to: dateTo,
      });
      const resp = await fetch(`/api/bridges/messenger/import-file?${qs.toString()}`, {
        method: "POST",
        headers: { "Content-Type": "application/octet-stream" },
        body: file,
      });
      r = await resp.json().catch(() => ({}));
      if (!resp.ok) throw new Error(r.error || `HTTP ${resp.status}`);
    } else {
      const encoded = [];
      for (const f of files) {
        const txt = await f.text();
        encoded.push({ filename: f.name || "message_1.json", text: txt });
      }
      r = await apiJson("/api/bridges/messenger/import", {
        method: "POST",
        body: JSON.stringify({
          files: encoded,
          owner_user_id: owner,
          scope,
          chat_filter: chatFilter,
          lookback_days: lookbackDays,
          date_from: dateFrom,
          date_to: dateTo,
        }),
      });
    }
    const detailsRows = (r.chat_details || []).slice(0, 15).map((c) => {
      const span = c.oldest && c.newest ? `${fmtDateOnly(c.oldest)} → ${fmtDateOnly(c.newest)}` : "—";
      const mergeTag = c.merged_into_live ? ' <span class="pill pill-ok">połączono z czatem na żywo</span>' : "";
      return `<li><strong>${esc(c.chat_name)}</strong> (${esc(c.scope)}) — nowe: <strong>${c.saved_new}</strong>, duplikaty: ${c.duplicates_skipped}, zakres: ${esc(span)}${mergeTag}</li>`;
    }).join("");
    const spanAll = r.oldest_sent_at && r.newest_sent_at
      ? ` • okres: <strong>${fmtDateOnly(r.oldest_sent_at)} → ${fmtDateOnly(r.newest_sent_at)}</strong>`
      : "";
    const skipNote = r.chats_skipped_by_filter ? ` (pominięto niezaznaczonych/odfiltrowanych czatów: ${r.chats_skipped_by_filter})` : "";
    const dateNote = r.filtered_by_date ? ` • poza oknem dat: ${r.filtered_by_date}` : "";
    if (resBox) {
      resBox.innerHTML = `<div class="alert alert-ok">
        ✅ <strong>Import Messengera zakończony!</strong> Zaimportowane czaty: <strong>${r.chats_matched ?? 0}</strong>${skipNote} • zapisano nowych: <strong>${r.saved_new ?? 0}</strong> (duplikaty pominięte: ${r.duplicates_skipped ?? 0})${dateNote}${spanAll}.
        ${detailsRows ? `<ul class="sent-list mt-8">${detailsRows}</ul>` : ""}
      </div>`;
    }
    showToast(`Zaimportowano ${r.saved_new ?? 0} wiadomości Messengera (${r.chats_matched ?? 0} czatów)`);
    await loadBridgesTab();
  } catch (err) {
    if (resBox) resBox.innerHTML = `<div class="alert alert-err">❌ Błąd importu Messengera: ${esc(err.message)}</div>`;
    throw err;
  } finally {
    if (btn) btn.disabled = false;
    setTimeout(() => pollActiveJobsNow(), 180);
  }
}

function renderMatrixConsole(bridge, data) {
  const consoleEl = bridge === "whatsapp" ? $("#wa-console") : $("#fb-console");
  const lines = (data.messages || []).map((m) => `[${m.is_bot ? data.bot : "Ty"}]: ${m.body}`);
  const txt = lines.length ? lines.join("\n\n") : "Brak jeszcze wiadomości z botem. Kliknij akcję powyżej.";
  consoleEl.textContent = txt;
  consoleEl.scrollTop = consoleEl.scrollHeight;

  if (bridge === "whatsapp") {
    const qrBox = $("#wa-qr-box");
    if (data.qr_data_url) {
      qrBox.innerHTML = `<img src="${data.qr_data_url}" alt="WhatsApp QR" /><span>Zeskanuj w WhatsApp → Urządzenia powiązane</span>`;
      qrBox.classList.remove("hidden");
    } else {
      qrBox.classList.add("hidden");
      qrBox.innerHTML = "";
    }
  }

  // Keep Pairing Modal synced in real time if currently open for this bridge!
  if (pairModalState && pairModalState.platform === bridge) {
    const mCons = $("#pair-modal-console");
    if (mCons) { mCons.textContent = txt; mCons.scrollTop = mCons.scrollHeight; }
    const stBox = $("#pair-modal-status");
    const qrWrap = $("#pair-modal-qr-wrap");
    const qrEl = $("#pair-modal-qr");
    const stepsEl = $("#pair-modal-steps");

    if (data.state === "logged_in") {
      stopBridgePolling();
      qrWrap.classList.add("hidden");
      stBox.innerHTML = `<div class="alert alert-ok">✅ <strong>Sparowano pomyślnie (${esc(bridge)} / @${esc(pairModalState.user)})!</strong> Mostek synchronizuje czaty w tle. Możesz zamknąć okno lub od razu użyć Backfillu.</div>`;
      showToast(`Sparowano ${bridge} (@${pairModalState.user})!`);
      loadBridgesTab().catch(() => {});
    } else if (data.state === "timed_out") {
      stopBridgePolling();
      qrWrap.classList.add("hidden");
      stBox.innerHTML = `<div class="alert alert-warn">⏱️ Kod QR wygasł. Kliknij <strong>🔄 Generuj / odśwież kod QR</strong> powyżej, aby wygenerować nowy.</div>`;
    } else if (bridge === "whatsapp" && data.qr_data_url) {
      stBox.innerHTML = `<div class="alert alert-info">📱 Kod QR jest aktywny i odświeża się automatycznie co ~20 s. Zeskanuj go telefonem!</div>`;
      qrEl.innerHTML = `<img src="${data.qr_data_url}" alt="WhatsApp QR" /><span>WhatsApp → Urządzenia powiązane → Połącz urządzenie</span>`;
      stepsEl.textContent = "Na telefonie otwórz WhatsApp → Ustawienia → Urządzenia powiązane → Połącz urządzenie i zeskanuj powyższy kod. Po zeskanowaniu okno wykryje połączenie automatycznie.";
      qrWrap.classList.remove("hidden");
    } else if (bridge === "whatsapp" && pairModalState.mode === "phone") {
      const lastBot = [...(data.messages || [])].reverse().find((m) => m.is_bot);
      stBox.innerHTML = `<div class="alert alert-info">🔢 ${esc(lastBot ? lastBot.body : "Podaj numer telefonu w formacie +48... poniżej.")}</div>`;
    } else if (bridge === "whatsapp" && !data.qr_data_url) {
      const lastBot = [...(data.messages || [])].reverse().find((m) => m.is_bot);
      if (lastBot && /already|error|failed|invalid|limit|błąd/i.test(lastBot.body || "")) {
        stBox.innerHTML = `<div class="alert alert-warn">⚠️ Odpowiedź bota: ${esc(lastBot.body)}</div>`;
      }
    } else if (bridge === "messenger" && data.state === "pin_required") {
      const lastBot = [...(data.messages || [])].reverse().find((m) => m.is_bot);
      stBox.innerHTML = `<div class="alert alert-warn">🔐 <strong>Wymagany PIN bezpiecznej pamięci Messengera (E2EE Backfill):</strong> ${esc(lastBot ? lastBot.body : "Podaj 6-cyfrowy PIN lub 40-znakowy kod odzyskiwania, aby odszyfrować historię czatów E2EE.")}</div>`;
      const rWrap = $("#pair-modal-reply-wrap");
      if (rWrap) rWrap.classList.remove("hidden");
      const rLbl = $("#pair-modal-reply-lbl");
      if (rLbl) rLbl.textContent = "🔐 Wpisz 6-cyfrowy PIN bezpiecznej pamięci Messengera (lub 40-znakowy kod odzyskiwania):";
      const rInp = $("#pair-modal-reply-input");
      if (rInp) {
        rInp.rows = 1;
        rInp.placeholder = "Np. 123456 (PIN jest automatycznie ukrywany w logach)";
        rInp.focus();
      }
    } else if (bridge === "messenger") {
      const lastBot = [...(data.messages || [])].reverse().find((m) => m.is_bot);
      stBox.innerHTML = `<div class="alert alert-info">💙 ${esc(lastBot ? lastBot.body : "Wklej cookies lub Copy as cURL z facebook.com / messenger.com poniżej.")}</div>`;
    }
  }
}

function closePairModal() {
  pairModalState = null;
  stopBridgePolling();
  $("#pair-modal")?.classList.add("hidden");
}

async function openPairModal({ platform, user = "przemek", mode = "qr", expectedPhone = "" }) {
  const modal = $("#pair-modal");
  if (!modal) return;
  stopBridgePolling();
  pairModalState = { platform, user, mode, expectedPhone, initialSigCount: 0, initialSigAccounts: [] };

  const daysSel = $("#pair-modal-days");
  const srcDays = platform === "whatsapp" ? $("#wa-pair-backfill-days")
    : (platform === "messenger" ? $("#fb-pair-backfill-days") : $("#signal-pair-backfill-days"));
  if (daysSel && srcDays && Array.from(daysSel.options).some((o) => o.value === srcDays.value)) {
    daysSel.value = srcDays.value;
  }

  const qrWrap = $("#pair-modal-qr-wrap");
  const replyWrap = $("#pair-modal-reply-wrap");
  const phoneBtn = $("#btn-pair-phone");
  const cancelBtn = $("#btn-pair-cancel-flow");
  const regenBtn = $("#btn-pair-regen");
  const logDrawer = $("#pair-modal-log-drawer");

  qrWrap.classList.add("hidden");
  replyWrap.classList.add("hidden");
  phoneBtn.classList.toggle("hidden", platform !== "whatsapp");
  cancelBtn.classList.toggle("hidden", platform === "signal");
  logDrawer.classList.toggle("hidden", platform === "signal");
  regenBtn.textContent = platform === "messenger" ? "🍪 Nowa sesja Facebook" : "🔄 Generuj / odśwież kod QR";

  if (platform === "whatsapp") {
    $("#wa-user").value = user;
    $("#pair-modal-title").textContent = `💚 Parowanie WhatsApp — @${user}`;
    $("#pair-modal-sub").textContent = "Tryb Hard Read-Only (0 wysyłania, 0 read receipts). Zeskanuj kod QR telefonem.";
    if (mode === "phone") {
      replyWrap.classList.remove("hidden");
      $("#pair-modal-reply-lbl").textContent = "Wpisz swój numer telefonu (+48...) i wyślij do @whatsappbot:";
      $("#pair-modal-reply-input").value = "";
      $("#pair-modal-reply-input").rows = 2;
    }
    modal.classList.remove("hidden");
    await startPairModalFlow();
  } else if (platform === "messenger") {
    $("#fb-user").value = user;
    $("#pair-modal-title").textContent = `💙 Parowanie Facebook Messenger — @${user}`;
    $("#pair-modal-sub").textContent = "Tryb Hard Read-Only E2EE. Wklej JSON cookies lub Copy as cURL (dane są maskowane).";
    replyWrap.classList.remove("hidden");
    $("#pair-modal-reply-lbl").textContent = "Wklej JSON z cookies lub Copy as cURL dla @facebookbot:";
    $("#pair-modal-reply-input").value = "";
    $("#pair-modal-reply-input").rows = 3;
    logDrawer.open = true;
    modal.classList.remove("hidden");
    await startPairModalFlow();
  } else if (platform === "signal") {
    const whoLbl = user ? ` — @${user}${expectedPhone ? ` (${expectedPhone})` : ""}` : " (kolejne urządzenie)";
    $("#pair-modal-title").textContent = `💬 Parowanie Signal${whoLbl}`;
    $("#pair-modal-sub").textContent = user
      ? `Dwukierunkowy czat 1:1 (Notatka dla siebie + sejf PRIVATE:${user}) i wspólne grupy. Nie nadpisuje już sparowanych kont innych domowników.`
      : "Dwukierunkowy czat 1:1 z Alfredem + sejfy osobiste (wiele kont równolegle).";
    modal.classList.remove("hidden");
    await startPairModalFlow();
  }
}

async function startPairModalFlow() {
  if (!pairModalState) return;
  const { platform, user, mode } = pairModalState;
  const days = Number($("#pair-modal-days")?.value ?? 90);
  const stBox = $("#pair-modal-status");
  const qrWrap = $("#pair-modal-qr-wrap");
  const qrEl = $("#pair-modal-qr");
  const stepsEl = $("#pair-modal-steps");

  if (platform === "whatsapp") {
    if ($("#wa-pair-backfill-days") && Array.from($("#wa-pair-backfill-days").options).some((o) => o.value === String(days))) {
      $("#wa-pair-backfill-days").value = String(days);
    }
    const act = mode === "phone" ? "login_phone" : "login_qr";
    stBox.innerHTML = `<div class="alert alert-info">⏳ Generuję ${mode === "phone" ? "sesję parowania telefonem" : "świeży kod QR WhatsApp"} (okno historii: ${days === 0 ? "pełna" : days + " dni"})… Może to potrwać 3–8 sekund.</div>`;
    qrWrap.classList.add("hidden");
    const res = await triggerMatrixAction("whatsapp", act);
    if (pairModalState && pairModalState.platform === "whatsapp" && res && res.state !== "logged_in" && res.state !== "timed_out") {
      if (waPollTimer) clearInterval(waPollTimer);
      waPollTimer = setInterval(() => pollMatrixBridge("whatsapp"), 2000);
    }
  } else if (platform === "messenger") {
    if ($("#fb-pair-backfill-days") && Array.from($("#fb-pair-backfill-days").options).some((o) => o.value === String(days))) {
      $("#fb-pair-backfill-days").value = String(days);
    }
    stBox.innerHTML = `<div class="alert alert-info">⏳ Inicjuję logowanie Messenger (@facebookbot)…</div>`;
    const res = await triggerMatrixAction("messenger", mode === "messenger" ? "login_messenger" : "login_facebook");
    if (pairModalState && pairModalState.platform === "messenger" && res && res.state !== "logged_in" && res.state !== "timed_out") {
      if (fbPollTimer) clearInterval(fbPollTimer);
      fbPollTimer = setInterval(() => pollMatrixBridge("messenger"), 3000);
    }
  } else if (platform === "signal") {
    const ownerTag = (user || "").trim().toLowerCase();
    const devName = ownerTag ? `alfred-${ownerTag}` : "alfred";
    const expPh = pairModalState?.expectedPhone || "";
    stBox.innerHTML = `<div class="alert alert-info">⏳ Generuję kod QR Signal Linked Device${ownerTag ? ` dla <strong>@${esc(ownerTag)}</strong>` : ""}…</div>`;
    qrWrap.classList.add("hidden");
    try {
      const pre = await apiJson("/api/bridges/signal/status?refresh=1").catch(() => ({ accounts: [] }));
      const preList = Array.isArray(pre.accounts) ? pre.accounts : [];
      pairModalState.initialSigCount = preList.length;
      pairModalState.initialSigAccounts = preList;
      const qrParams = new URLSearchParams({
        device_name: devName,
        backfill_days: String(days),
      });
      if (ownerTag) qrParams.set("owner", ownerTag);
      const data = await apiJson(`/api/bridges/signal/qr?${qrParams.toString()}`);
      const phoneHint = ownerTag
        ? `Telefon @${ownerTag}${expPh ? ` (${expPh})` : ""}: Signal → Ustawienia → Powiązane urządzenia → +`
        : "Signal → Ustawienia → Powiązane urządzenia → +";
      qrEl.innerHTML = `<img src="${data.qr_data_url}" alt="Signal QR" /><span>${esc(phoneHint)}</span>`;
      stepsEl.textContent = data.history_transfer_hint || "Zeskanuj kod w aplikacji Signal na telefonie i zatwierdź transfer historii (~45 dni).";
      qrWrap.classList.remove("hidden");
      stBox.innerHTML = `<div class="alert alert-info">📱 Zeskanuj kod QR aplikacją Signal${ownerTag ? ` na telefonie <strong>@${esc(ownerTag)}</strong>` : " na telefonie"}. Okno automatycznie wykryje nowe sparowane konto.</div>`;
      // Also mirror into inline box on the page
      const box = $("#signal-qr-box");
      if (box) {
        box.innerHTML = `<img src="${data.qr_data_url}" alt="Signal QR" /><span>${esc(phoneHint)}</span>`;
        box.classList.remove("hidden");
      }
      if (sigPollTimer) clearInterval(sigPollTimer);
      sigPollTimer = setInterval(async () => {
        try {
          const st = await apiJson("/api/bridges/signal/status?refresh=1");
          const nowList = Array.isArray(st.accounts) ? st.accounts : [];
          const prevSet = new Set(pairModalState?.initialSigAccounts || []);
          const added = nowList.filter((a) => !prevSet.has(a));
          if (added.length > 0 || nowList.length > (pairModalState?.initialSigCount ?? 0)) {
            stopBridgePolling();
            qrWrap.classList.add("hidden");
            const addedLbl = added.length ? added.join(", ") : nowList.join(", ");
            stBox.innerHTML = `<div class="alert alert-ok">✅ <strong>Signal sparowany!</strong> Dodano konto: <code>${esc(addedLbl)}</code>. Worker automatycznie uruchomi nasłuch w ciągu kilku sekund.</div>`;
            showToast(`Sparowano konto Signal: ${addedLbl}`);
            loadBridgesTab().catch(() => {});
          }
        } catch {}
      }, 2500);
    } catch (err) {
      stBox.innerHTML = `<div class="alert alert-err">❌ Błąd generowania QR Signal: ${esc(err.message)}</div>`;
    }
  }
}

async function pollMatrixBridge(bridge) {
  const user = bridge === "whatsapp" ? $("#wa-user").value : $("#fb-user").value;
  try {
    const data = await apiJson(`/api/bridges/matrix/poll?bridge=${encodeURIComponent(bridge)}&user=${encodeURIComponent(user)}`);
    renderMatrixConsole(bridge, data);
  } catch (err) {
    const el = bridge === "whatsapp" ? $("#wa-console") : $("#fb-console");
    el.textContent = `Błąd odczytu: ${err.message}`;
  }
}

async function triggerMatrixAction(bridge, action, payload = "") {
  const user = bridge === "whatsapp" ? $("#wa-user").value : $("#fb-user").value;
  const el = bridge === "whatsapp" ? $("#wa-console") : $("#fb-console");
  const bfSel = bridge === "whatsapp" ? $("#wa-pair-backfill-days") : $("#fb-pair-backfill-days");
  const backfillDays = action.startsWith("login_") && bfSel ? Number(bfSel.value) : null;
  el.textContent = backfillDays !== null
    ? `Konfiguruję długość backfillu (${backfillDays === 0 ? "pełna historia" : backfillDays + " dni"}) i wysyłam '${action}' do bota ${bridge} (${user})…`
    : `Wysyłam '${action}' do bota ${bridge} (${user})…`;
  try {
    const body = { bridge, user, action, payload };
    if (backfillDays !== null) body.backfill_days = backfillDays;
    const data = await apiJson("/api/bridges/matrix/action", {
      method: "POST",
      body: JSON.stringify(body),
    });
    renderMatrixConsole(bridge, data);
    const terminal = data.state === "logged_in" || data.state === "timed_out" || data.state === "cancelled";
    const modalClosedMidFlight = !pairModalState && action.startsWith("login_");
    if (bridge === "whatsapp" && (action === "login_qr" || action === "login_phone") && !terminal && !modalClosedMidFlight) {
      const dr = $("#wa-console-drawer");
      if (dr) dr.open = true;
      if (waPollTimer) clearInterval(waPollTimer);
      waPollTimer = setInterval(() => pollMatrixBridge("whatsapp"), 3000);
    }
    if (bridge === "messenger" && action.startsWith("login_") && !terminal && !modalClosedMidFlight) {
      const dr = $("#fb-console-drawer");
      if (dr) dr.open = true;
      if (fbPollTimer) clearInterval(fbPollTimer);
      fbPollTimer = setInterval(() => pollMatrixBridge("messenger"), 4000);
    }
    if (action === "cancel" || action === "logout") stopBridgePolling();
    return data;
  } catch (err) {
    el.textContent = `Błąd: ${err.message}`;
    if (pairModalState && pairModalState.platform === bridge) {
      const stBox = $("#pair-modal-status");
      if (stBox) stBox.innerHTML = `<div class="alert alert-err">❌ Błąd połączenia z mostkiem (${esc(bridge)}): ${esc(err.message)}</div>`;
    }
    showToast(err.message, true);
    return null;
  }
}

async function runPurgeBridgeLogins() {
  const platforms = $$(".purge-login-platform:checked").map((el) => el.value);
  const users = $$(".purge-login-user:checked").map((el) => el.value);
  const clearSync = $("#purge-login-sync-tokens").checked;
  const phrase = ($("#purge-logins-phrase").value || "").trim();
  if (!platforms.length) { showToast("Wybierz przynajmniej jedną platformę", true); return; }
  if (phrase.toUpperCase() !== "WYLOGUJ") { showToast("Wpisz WYLOGUJ aby potwierdzić", true); return; }

  const res = await apiJson("/api/bridges/logins/purge", {
    method: "POST",
    body: JSON.stringify({
      platforms,
      users,
      clear_sync_tokens: clearSync,
      confirm: true,
      confirm_phrase: phrase,
    }),
  });
  $("#purge-logins-phrase").value = "";
  $("#btn-purge-logins").disabled = true;
  $("#purge-logins-result").innerHTML = `<div class="alert alert-ok">
    Zakończono usuwanie loginów (${esc(platforms.join(", "))}). Wyczyszczone tokeny sync Redis: ${res.sync_tokens_cleared ?? 0}. Pamięć Alfreda pozostała nietknięta.
    <pre class="log-pre mt-8">${esc(JSON.stringify(res.results, null, 2))}</pre>
  </div>`;
  showToast("Usunięto wybrane loginy aplikacji czatowych");
  await loadBridgesTab();
}

// ---------------------------------------------------------------------------
// TAB 5: TOKENS & CONFIG (.env)
// ---------------------------------------------------------------------------

const GROUP_TITLES = {
  gemini: "☁️ Google Gemini API & Router Warstwy 2",
  home_assistant: "🏠 Home Assistant",
  signal: "💬 Signal 1:1",
  audio: "🎙️ Audio Wyse, STT i Piper PL TTS",
  calendar: "📅 Kalendarze iCal / ICS",
  proactive: "🔔 Proaktywność, Cisza Nocna i Czas Dojazdu",
  bridges: "🔒 Mostki Matrix Hard Read-Only (tylko podgląd)",
};

// ---------------------------------------------------------------------------
// TAB 2B: PROACTIVE ALERTS, MEETINGS (+TRAVEL) & VOICE->SIGNAL FALLBACK
// ---------------------------------------------------------------------------

function initDefaultReminderDateTime() {
  const inp = $("#pro-rem-due");
  if (!inp || inp.value) return;
  const d = new Date(Date.now() + 45 * 60000);
  const pad = (n) => String(n).padStart(2, "0");
  inp.value = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function channelBadgeHtml(ch) {
  const c = String(ch || "suppressed").toLowerCase();
  if (c === "voice") return '<span class="pill pill-ok">🔊 Głos (mieszkanie)</span>';
  if (c === "voice+signal") return '<span class="pill pill-blue">🔊+💬 Głos + Signal</span>';
  if (c === "signal") return '<span class="pill pill-purple">💬 Signal 1:1</span>';
  return '<span class="pill pill-muted">🔇 Wstrzymane</span>';
}

function proactiveSourceLabel(src) {
  const map = {
    calendar: "📅 Kalendarz",
    reminder: "⏰ Przypomnienie",
    message_digest: "💬 Pilny czat",
    system_health: "🩺 System",
    manual_test: "🧪 Test",
  };
  return map[src] || src || "—";
}

function describeCalendarTimingClient(it) {
  if (it && it.relative_label && it.day_bucket) {
    return {
      day_bucket: String(it.day_bucket),
      bucket_label: String(it.bucket_label || it.relative_label),
      relative_label: String(it.relative_label),
      date_short: String(it.date_short || fmtDateOnly(String(it.start || "").slice(0, 10))),
      time_label: String(it.time_label || (it.all_day ? "cały dzień" : (it.start_hhmm || ""))),
      week_diff: typeof it.week_diff === "number" ? it.week_diff : null,
    };
  }
  const raw = String(it?.start || "");
  const d = raw ? new Date(raw) : null;
  if (!d || Number.isNaN(d.getTime())) {
    return {
      day_bucket: "later",
      bucket_label: "Zaplanowane",
      relative_label: "",
      date_short: raw ? fmtDateOnly(raw.slice(0, 10)) : "—",
      time_label: it?.all_day ? "cały dzień" : (it?.start_hhmm || "—"),
      week_diff: null,
    };
  }
  const now = new Date();
  const todayMid = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const evMid = new Date(d.getFullYear(), d.getMonth(), d.getDate());
  const deltaDays = Math.round((evMid - todayMid) / 86400000);
  const monOf = (dtObj) => {
    const wd = (dtObj.getDay() + 6) % 7;
    return new Date(dtObj.getFullYear(), dtObj.getMonth(), dtObj.getDate() - wd);
  };
  const weekDiff = Math.round((monOf(evMid) - monOf(todayMid)) / (7 * 86400000));
  const wdS = ["ndz.", "pon.", "wt.", "śr.", "czw.", "pt.", "sob."][evMid.getDay()];
  const wdF = ["niedziela", "poniedziałek", "wtorek", "środa", "czwartek", "piątek", "sobota"][evMid.getDay()];
  const pad2 = (n) => String(n).padStart(2, "0");
  const dm = `${pad2(evMid.getDate())}.${pad2(evMid.getMonth() + 1)}`;
  const yr = evMid.getFullYear() !== todayMid.getFullYear() ? `.${evMid.getFullYear()}` : "";
  let day_bucket = "later";
  let relative_label = `Za ${weekDiff} tyg.`;
  let bucket_label = `Za ${weekDiff} tygodni`;
  if (deltaDays < 0) {
    day_bucket = "past";
    relative_label = deltaDays === -1 ? "Wczoraj" : `${Math.abs(deltaDays)} dni temu`;
    bucket_label = "Minione";
  } else if (deltaDays === 0) {
    day_bucket = "today";
    relative_label = "Dzisiaj";
    bucket_label = `Dzisiaj (${wdF}, ${dm})`;
  } else if (deltaDays === 1) {
    day_bucket = "tomorrow";
    relative_label = "Jutro";
    bucket_label = `Jutro (${wdF}, ${dm})`;
  } else if (deltaDays === 2 && weekDiff === 0) {
    day_bucket = "this_week";
    relative_label = "Pojutrze";
    bucket_label = "W tym tygodniu";
  } else if (weekDiff === 0) {
    day_bucket = "this_week";
    relative_label = "W tym tyg.";
    bucket_label = "W tym tygodniu";
  } else if (weekDiff === 1) {
    day_bucket = "next_week";
    relative_label = deltaDays === 2 ? "Pojutrze (za tydz.)" : "Za tydzień";
    bucket_label = "Za tydzień";
  } else if (weekDiff === 2) {
    day_bucket = "in_2_weeks";
    relative_label = "Za 2 tyg.";
    bucket_label = "Za 2 tygodnie";
  }
  const time_label = it?.all_day ? "cały dzień" : `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
  return {
    day_bucket,
    bucket_label,
    relative_label,
    date_short: `${wdS} ${dm}${yr}`,
    time_label,
    week_diff: weekDiff,
  };
}

function calendarDayPillHtml(it) {
  const t = describeCalendarTimingClient(it);
  if (!t.relative_label) return "";
  const clsMap = {
    today: "pill-ok",
    tomorrow: "pill-blue",
    this_week: "pill-purple",
    next_week: "pill-warn",
    in_2_weeks: "pill-muted",
    later: "pill-muted",
    past: "pill-err",
  };
  const cls = clsMap[t.day_bucket] || "pill-muted";
  return `<span class="pill ${cls} cal-day-pill">${esc(t.relative_label)}</span>`;
}

async function loadProactiveTab(forceRefreshCal = false) {
  initDefaultReminderDateTime();
  const days = Number($("#pro-upcoming-days")?.value || 7);
  const data = await apiJson(`/api/proactive/overview?refresh=${forceRefreshCal ? 1 : 0}&days=${encodeURIComponent(days)}`);
  if (typeof data.debug_mode === "boolean") setDebugModeUI(data.debug_mode);
  const p = data.policy || {};
  const tc = data.travel_config || {};

  // Policy live banner
  const ban = $("#proactive-policy-banner");
  if (ban) {
    const chBadge = channelBadgeHtml(p.chosen_channel);
    const sigBadge = data.signal_ready
      ? '<span class="pill pill-ok">Signal: aktywny</span>'
      : '<span class="pill pill-warn">Signal: dry-run (skonfiguruj numer)</span>';
    const qhTxt = p.in_quiet_hours ? `<span class="pill pill-warn">🌙 Cisza nocna (${esc(p.quiet_hours)})</span>` : `<span class="pill pill-muted">Cisza: ${esc(p.quiet_hours || "wył.")}</span>`;
    const fbTxt = p.fallback_label ? `<div class="mt-4">↪️ <strong>Powód przełączenia na Signal:</strong> ${esc(p.fallback_label)}</div>` : "";
    const hhName = p.household_group_name || "kanał domowy";
    const formatSigRec = (r) => (r === "household_group" ? `🏠 ${hhName}` : r);
    const sigRecs = (p.signal_recipients || []).length ? ` • Kanał Signal: <code>${esc(p.signal_recipients.map(formatSigRec).join(", "))}</code>` : "";
    const hhGrpBadge = p.household_group_name
      ? `<span class="pill pill-ok" title="Wspólne alerty oraz dotyczące Romka trafiają raz na tę grupę (bez duplikowania na 1:1)">🏠 Signal: ${esc(p.household_group_name)}</span>`
      : '<span class="pill pill-warn" title="Utwórz lub wybierz grupę domową w Integracje Czatów → Signal">🏠 Signal: brak grupy domowej</span>';
    const zoneTxt = p.target_zone ? ` • Strefa głosu: <code>${esc(p.target_zone)}</code>` : "";
    ban.innerHTML = `<div class="alert ${p.allow_voice ? "alert-ok" : "alert-info"}">
      <div class="dbg-pills" style="margin-bottom:4px">
        ${chBadge}
        <span class="pill pill-blue">HouseMode: ${esc(p.house_mode || "?")}</span>
        <span class="pill ${p.ha_house_mode && p.ha_house_mode !== "day" ? "pill-warn" : "pill-muted"}">HA: ${esc(p.ha_house_mode || "day")}</span>
        ${p.remote_audience ? '<span class="pill pill-warn">📞 REMOTE_AUDIENCE</span>' : ""}
        ${p.private_mode ? '<span class="pill pill-warn">🔕 TRYB PRYWATNY</span>' : ""}
        ${qhTxt}
        ${sigBadge}
        ${hhGrpBadge}
      </div>
      <div>${p.allow_voice ? "🔊 W obecnym trybie mieszkania pilne komunikaty wspólne są ogłaszane <strong>głosowo</strong>." : "💬 Obecny tryb mieszkania nie pozwala na głos — wspólne alerty i dot. Romka idą raz na <strong>kanał domowy Signal</strong>, a indywidualne na <strong>1:1</strong>."}${zoneTxt}${sigRecs}</div>
      ${fbTxt}
    </div>`;
  }

  // Highlight active HA mode button
  $$("[data-ha-mode]").forEach((btn) => {
    const isActive = btn.dataset.haMode === (p.ha_house_mode || "day");
    btn.classList.toggle("btn-primary", isActive);
    btn.classList.toggle("btn-secondary", !isActive);
  });

  const tPill = $("#proactive-travel-pill");
  if (tPill) {
    const kpCnt = Object.keys(tc.known_places || {}).length;
    tPill.textContent = `🚗 Dojazd: ${tc.provider || "static"} • dom. ${tc.default_travel_minutes ?? 20}m (+${tc.departure_buffer_minutes ?? 10}m) • znane: ${kpCnt} • iCal: ${tc.calendar_feeds_count ?? 0}`;
  }

  // Upcoming meetings & reminders
  const up = data.upcoming || [];
  if ($("#proactive-upcoming-count")) $("#proactive-upcoming-count").textContent = `${up.length} pozycji`;
  const upBody = $("#proactive-upcoming-tbody");
  if (upBody) {
    if (up.length) {
      let lastBucket = null;
      const rows = [];
      for (const it of up) {
        const t = describeCalendarTimingClient(it);
        if (t.bucket_label && t.bucket_label !== lastBucket) {
          lastBucket = t.bucket_label;
          rows.push(`<tr class="cal-day-group-row"><td colspan="5">📅 ${esc(t.bucket_label)}</td></tr>`);
        }
        const leaveInfo = it.all_day
          ? ""
          : (!it.is_online && it.travel_minutes > 0 && it.leave_hhmm
              ? `<div class="muted-note mt-4">🚗 Wyjście: <strong>${esc(it.leave_hhmm)}</strong></div>`
              : `<div class="muted-note mt-4">💻 Online / bez dojazdu</div>`);
        const travelCell = it.all_day
          ? `<span class="pill pill-muted">cały dzień</span>`
          : (!it.is_online && it.travel_minutes > 0
              ? `<span class="pill pill-warn">${it.travel_minutes} min</span><div class="muted-note">${esc(it.travel_label || "")}</div>`
              : `<span class="pill pill-muted">0 min</span>`);
        const actions = it.kind === "reminder"
          ? `<div class="btn-row">
               <button type="button" class="btn btn-secondary btn-sm" data-rem-status="done" data-rem-id="${it.id}" title="${it.recurrence && it.recurrence !== "none" ? "Zakończ obecny cykl i przesuń na kolejny" : "Oznacz jako zrobione"}">✓</button>
               <button type="button" class="btn btn-secondary btn-sm" data-rem-status="snooze" data-rem-id="${it.id}" title="Przełóż o 24h">💤</button>
               <button type="button" class="btn btn-danger btn-sm" data-rem-status="delete" data-rem-id="${it.id}" title="Usuń">🗑️</button>
             </div>`
          : `<span class="pill pill-muted">${esc(it.calendar_name || "Kalendarz")}</span>`;
        const recLblMap = { daily: "🔁 Codziennie", weekly: "🔁 Co tydzień", monthly: "🔁 Co miesiąc", yearly: "🔁 Co rok" };
        const recPill = recLblMap[it.recurrence] ? `<div class="mt-4"><span class="pill pill-purple">${recLblMap[it.recurrence]}</span></div>` : "";
        const concernsBadge = it.concerns_label
          ? `<div class="muted-note mt-4" title="${esc(it.concerns_reason || "")}">👤 ${esc(it.concerns_label)}${it.concerns_method === "semantic" ? " <span class=\"pill pill-purple\" style=\"font-size:10px;padding:1px 5px\">semant.</span>" : ""}</div>`
          : "";
        rows.push(`<tr data-cal-date="${esc(String(it.start || "").slice(0, 10))}" data-cal-end="${esc(it.end_date_inclusive || "")}">
          <td style="white-space:nowrap">
            <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
              ${calendarDayPillHtml(it)}
              <strong>${esc(t.date_short)}</strong>
            </div>
            <div class="mt-4"><strong>${esc(t.time_label || it.start_hhmm || "—")}</strong></div>
            ${leaveInfo}${recPill}
          </td>
          <td><strong>${esc(it.title)}</strong>${it.location ? `<div class="muted-note">📍 ${esc(it.location)}</div>` : ""}${it.details ? `<div class="muted-note">${esc(it.details)}</div>` : ""}</td>
          <td>${travelCell}</td>
          <td>${scopePillHtml(it.scope)}${concernsBadge || `<div class="muted-note mt-4">→ ${it.recipient && it.recipient !== "household" ? personLinkPillHtml(it.recipient) : "👥 household"}</div>`}</td>
          <td>${actions}</td>
        </tr>`);
      }
      upBody.innerHTML = rows.join("");
    } else {
      upBody.innerHTML = '<tr><td colspan="5" class="muted-note">Brak nadchodzących spotkań w kalendarzach i przypomnień w wybranym okresie.</td></tr>';
    }
  }

  // Active action-today chat tasks (auto-expiring)
  const digs = data.action_digests || [];
  if ($("#proactive-digests-count")) $("#proactive-digests-count").textContent = `${digs.length} aktywnych`;
  const dBody = $("#proactive-digests-tbody");
  if (dBody) {
    dBody.innerHTML = digs.length
      ? digs.map((d) => {
          const expHtml = d.expires_at
            ? `<div class="muted-note">⏳ wygasa: ${fmtTime(d.expires_at)}</div>`
            : (d.recurrence && d.recurrence !== "none" ? '<div class="muted-note">♾️ cykliczne</div>' : "");
          const recOpts = [["none", "Jednorazowe"], ["daily", "Codziennie"], ["weekly", "Co tydzień"], ["monthly", "Co miesiąc"]].map(([v, l]) =>
            `<option value="${v}" ${(d.recurrence || "none") === v ? "selected" : ""}>${l}</option>`
          ).join("");
          return `<tr>
            <td>${scopePillHtml(d.scope)}<div class="mt-4"><strong>${esc(d.platform)}</strong>: ${esc(d.chat_name)}</div><div class="muted-note">${fmtTime(d.source_ts)}</div></td>
            <td>${digestStatusPillHtml(d.status, d.action_today, d.recurrence)}<div class="mt-4">${esc(d.summary)}</div></td>
            <td><code>${esc(d.deadline || "dziś")}</code>${expHtml}</td>
            <td><select class="select-sm" data-digest-recur="${d.id}">${recOpts}</select></td>
            <td><div class="btn-row">
              <button type="button" class="btn btn-primary btn-sm" data-digest-act="done" data-digest-id="${d.id}" title="Zrobione">✓</button>
              <button type="button" class="btn btn-secondary btn-sm" data-digest-act="snooze" data-digest-id="${d.id}" title="Przełóż na jutro (+24h)">💤</button>
              <button type="button" class="btn btn-danger btn-sm" data-digest-act="dismissed" data-digest-id="${d.id}" title="Odrzuć">✖</button>
            </div></td>
          </tr>`;
        }).join("")
      : '<tr><td colspan="5" class="muted-note">Brak aktywnych spraw na dziś z czatów — przeterminowane i stare zadania wygasły automatycznie 🎉</td></tr>';
  }

  // Notifications history table
  const notifs = data.notifications || [];
  if ($("#proactive-log-count")) $("#proactive-log-count").textContent = `${notifs.length} wpisów`;
  const nBody = $("#proactive-log-tbody");
  if (nBody) {
    nBody.innerHTML = notifs.length
      ? notifs.map((n) => {
          const stCls = n.status === "sent" ? "pill-ok" : (n.status === "dry_run" ? "pill-blue" : (n.status === "failed" ? "pill-err" : "pill-muted"));
          const fb = n.fallback_reason ? `<div class="muted-note">↪️ ${esc(n.fallback_reason)}</div>` : (n.zone ? `<div class="muted-note">📍 strefa: ${esc(n.zone)}</div>` : "");
          return `<tr>
            <td style="white-space:nowrap">${fmtTime(n.ts)}</td>
            <td>${esc(proactiveSourceLabel(n.source))}</td>
            <td><strong>${esc(n.title)}</strong><div class="muted-note">${esc(n.message)}</div></td>
            <td>${scopePillHtml(n.scope, n.flags)}<div class="muted-note mt-4">→ ${n.recipient && n.recipient !== "household" ? personLinkPillHtml(n.recipient) : "👥 household"}</div></td>
            <td>${channelBadgeHtml(n.channel)}${fb}</td>
            <td><span class="pill ${stCls}">${esc(n.status)}</span></td>
          </tr>`;
        }).join("")
      : '<tr><td colspan="6" class="muted-note">Brak wysłanych jeszcze powiadomień proaktywnych.</td></tr>';
  }
}

async function createProactiveReminder(e) {
  e.preventDefault();
  const title = ($("#pro-rem-title").value || "").trim();
  const due = ($("#pro-rem-due").value || "").trim();
  if (!title || !due) return;
  const travelRaw = ($("#pro-rem-travel").value || "").trim();
  await apiJson("/api/proactive/reminders", {
    method: "POST",
    body: JSON.stringify({
      title,
      due_at: due,
      location: ($("#pro-rem-loc").value || "").trim(),
      travel_minutes: travelRaw === "" ? null : Number(travelRaw),
      recipient: $("#pro-rem-recipient").value,
      scope: $("#pro-rem-scope").value,
      severity: $("#pro-rem-severity").value,
      recurrence: $("#pro-rem-recurrence")?.value || "none",
    }),
  });
  $("#pro-rem-title").value = "";
  $("#pro-rem-loc").value = "";
  $("#pro-rem-travel").value = "";
  showToast(`Dodano przypomnienie: ${title}`);
  await loadProactiveTab(false);
}

async function runProactiveSim(dryRun) {
  audioQueue.unlock();
  const res = await apiJson("/api/proactive/test", {
    method: "POST",
    body: JSON.stringify({
      title: ($("#pro-sim-title").value || "Spotkanie").trim(),
      location: ($("#pro-sim-loc").value || "").trim(),
      house_mode: $("#pro-sim-house-mode").value,
      ha_house_mode: $("#pro-sim-ha-mode").value,
      recipient: $("#pro-sim-recipient").value,
      scope: $("#pro-sim-scope").value,
      stage: $("#pro-sim-stage").value,
      remote_audience: !!$("#pro-sim-remote").checked,
      private_mode: !!$("#pro-sim-private").checked,
      children_present: !!$("#pro-sim-children").checked,
      dry_run: dryRun,
    }),
  });
  const d = res.delivery || {};
  const tr = res.travel || {};
  const audioHint = res.audio_wav_b64 ? ' • <span class="pill pill-ok">🔊 Odtwarzam podgląd głosu…</span>' : "";
  if (res.audio_wav_b64) audioQueue.enqueueBase64Wav(res.audio_wav_b64);
  const sigTo = (d.signal_sent_to || []).length ? `<div><strong>Odbiorcy Signal:</strong> <code>${esc(d.signal_sent_to.join(", "))}</code></div>` : "";
  const fb = d.fallback_label ? `<div><strong>Powód fallbacku na Signal:</strong> ${esc(d.fallback_label)} (<code>${esc(d.fallback_reason || "")}</code>)</div>` : "";
  $("#pro-sim-result").innerHTML = `<div class="alert ${d.voice_sent ? "alert-ok" : "alert-info"}">
    <div class="dbg-pills" style="margin-bottom:6px">
      ${channelBadgeHtml(d.channel)}
      <span class="pill pill-muted">Tryb: ${esc(d.house_mode || "?")}</span>
      <span class="pill pill-blue">🚗 ${esc(tr.label || `${tr.minutes} min`)}</span>
      <span class="pill pill-muted">${dryRun ? "SYMULACJA" : "WYSŁANO"}</span>
      ${audioHint}
    </div>
    ${fb}
    ${sigTo}
    <div class="mt-4"><strong>🗣️ Komunikat głosowy:</strong> ${esc(res.spoken_text)}</div>
    <div class="mt-4"><strong>💬 Wiadomość Signal:</strong><pre class="log-pre mt-4" style="max-height:110px">${esc(res.signal_text)}</pre></div>
  </div>`;
  showToast(dryRun ? `Symulacja: wybrano kanał ${d.channel}` : `Wysłano alert kanałem: ${d.channel}`);
  await loadProactiveTab(false);
}

let globalTtsConfigCache = null;

function formatTtsSpeed(speed) {
  const n = Number(speed);
  return `${(Number.isFinite(n) ? n : 1.0).toFixed(2)}×`;
}

function setTtsSpeedUi(speed) {
  const val = Math.max(0.5, Math.min(2.0, Number(speed) || 1.0));
  const inp = $("#tts-global-speed");
  const lbl = $("#tts-global-speed-label");
  if (inp) inp.value = val.toFixed(2);
  if (lbl) lbl.textContent = formatTtsSpeed(val);
}

function updateChatGlobalTtsPill(cfg) {
  const pill = $("#chat-global-tts-pill");
  if (!pill || !cfg) return;
  const eng = cfg.engine || "piper";
  const v = cfg.voice || "—";
  const spd = Number(cfg.speed || 1.0);
  const spdTag = Math.abs(spd - 1.0) >= 0.01 ? ` • ${formatTtsSpeed(spd)}` : "";
  pill.textContent = `🔊 ${eng}: ${v}${spdTag} ⚙️`;
  pill.title = `Aktywny globalny syntezator TTS całego Alfreda (${eng} / ${v} / tempo ${formatTtsSpeed(spd)}). Kliknij, aby zmienić w Konfiguracji.`;
}

function populateTtsVoiceDropdown(engineId, preferredVoice) {
  const sel = $("#tts-global-voice");
  const stepsWrap = $("#tts-supertonic-steps-wrap");
  if (stepsWrap) stepsWrap.classList.toggle("hidden", engineId !== "supertonic-3");
  if (!sel || !globalTtsConfigCache) return;
  const meta = (globalTtsConfigCache.engines || []).find((e) => e.id === engineId);
  const voices = (meta && meta.voices) || [];
  sel.innerHTML = voices.map((v) => `<option value="${esc(v.id)}">${esc(v.label || v.id)}</option>`).join("")
    || '<option value="">(brak głosów)</option>';
  const target = preferredVoice && voices.some((v) => v.id === preferredVoice)
    ? preferredVoice
    : (meta?.default_voice && voices.some((v) => v.id === meta.default_voice) ? meta.default_voice : (voices[0]?.id || ""));
  if (target) sel.value = target;
}

function renderTtsEngineCards(selectedEngine) {
  const wrap = $("#tts-engine-cards");
  if (!wrap || !globalTtsConfigCache) return;
  const activeEng = globalTtsConfigCache.engine;
  wrap.innerHTML = (globalTtsConfigCache.engines || []).map((e) => {
    const isSel = e.id === selectedEngine;
    const isActive = e.id === activeEng;
    const statusPill = e.installed
      ? '<span class="pill pill-ok">gotowy offline</span>'
      : '<span class="pill pill-err">brak wag/pakietu</span>';
    const activePill = isActive ? ' <span class="pill pill-blue">✓ AKTYWNY GLOBALNIE</span>' : "";
    const srKhz = e.sample_rate ? `${(e.sample_rate / 1000).toFixed(1).replace(/\.0$/, "")} kHz` : "";
    return `<div class="kpi-card tts-engine-card ${isSel ? "is-selected" : ""}" data-pick-tts-engine="${esc(e.id)}">
      <div class="card-header">
        <div class="kpi-title">${esc(e.name)}</div>
        <div class="btn-row">${statusPill}${activePill}</div>
      </div>
      <div class="kpi-sub mt-4">${esc(e.description || "")}</div>
      <div class="kpi-footer muted-note">Częstotliwość: <strong>${esc(srKhz)}</strong> • Dostępnych głosów: <strong>${(e.voices || []).length}</strong></div>
    </div>`;
  }).join("");
}

async function loadGlobalTtsConfig({ silent = false } = {}) {
  try {
    const cfg = await apiJson("/api/audio/tts/config");
    globalTtsConfigCache = cfg;
    updateChatGlobalTtsPill(cfg);
    const activePill = $("#tts-global-active-pill");
    if (activePill) {
      const spdStr = formatTtsSpeed(cfg.speed ?? 1.0);
      activePill.textContent = `Aktywny globalnie: ${cfg.engine} • ${cfg.voice} • ${spdStr}${cfg.engine === "supertonic-3" ? ` (${cfg.supertonic_steps} kroków)` : ""}`;
    }
    const engSel = $("#tts-global-engine");
    if (engSel) {
      engSel.value = cfg.engine || "piper";
      renderTtsEngineCards(engSel.value);
      populateTtsVoiceDropdown(engSel.value, cfg.voice);
    }
    setTtsSpeedUi(cfg.speed ?? 1.0);
    if ($("#tts-supertonic-steps") && cfg.supertonic_steps) {
      $("#tts-supertonic-steps").value = String(cfg.supertonic_steps);
    }
  } catch (err) {
    if (!silent) showToast(`Nie udało się pobrać konfiguracji TTS: ${err.message}`, true);
  }
}

async function testSelectedTtsVoice() {
  const engine = $("#tts-global-engine")?.value || "piper";
  const voice = $("#tts-global-voice")?.value || "";
  const speed = Number($("#tts-global-speed")?.value || 1.0);
  const steps = Number($("#tts-supertonic-steps")?.value || 8);
  const text = ($("#tts-test-text")?.value || "").trim() || "Dzień dobry, tu Alfred.";
  const btn = $("#btn-tts-test");
  const out = $("#tts-global-result");
  audioQueue.unlock();
  audioQueue.stop();
  if (btn) btn.disabled = true;
  if (out) out.innerHTML = `<div class="alert alert-info">⏳ Generowanie próbki na CPU (<code>${esc(engine)}:${esc(voice)}</code>, tempo <strong>${esc(formatTtsSpeed(speed))}</strong>)…</div>`;
  try {
    const res = await apiJson("/api/audio/tts", {
      method: "POST",
      body: JSON.stringify({
        text,
        engine,
        voice,
        speed,
        supertonic_steps: engine === "supertonic-3" ? steps : undefined,
      }),
    });
    if (res.wav_b64) audioQueue.enqueueBase64Wav(res.wav_b64);
    if (out) {
      out.innerHTML = `<div class="alert alert-ok">
        🔊 Odtwarzam próbkę: <strong>${esc(res.model)}</strong> • tempo: <strong>${esc(formatTtsSpeed(res.speed ?? speed))}</strong> • czas syntezy: <strong>${esc(res.latency_ms)} ms</strong> • długość audio: <strong>${esc(res.duration_ms)} ms</strong> • RTF: <strong>${esc(res.rtf ?? "—")}</strong> • ${esc(res.sample_rate)} Hz
      </div>`;
    }
  } catch (err) {
    if (out) out.innerHTML = `<div class="alert alert-err">Błąd syntezy próbki: ${esc(err.message)}</div>`;
    showToast(`Błąd testu TTS: ${err.message}`, true);
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function saveGlobalTtsConfig() {
  const engine = $("#tts-global-engine")?.value || "piper";
  const voice = $("#tts-global-voice")?.value || "";
  const speed = Number($("#tts-global-speed")?.value || 1.0);
  const steps = Number($("#tts-supertonic-steps")?.value || 8);
  const restartOrch = $("#tts-restart-orch") ? !!$("#tts-restart-orch").checked : true;
  const btn = $("#btn-tts-save-global");
  const out = $("#tts-global-result");
  if (btn) btn.disabled = true;
  if (out) out.innerHTML = `<div class="alert alert-info">⏳ Zapisywanie globalnego modelu TTS (<code>${esc(engine)}:${esc(voice)}</code>, tempo <strong>${esc(formatTtsSpeed(speed))}</strong>)${restartOrch ? " i restart orchestratora" : ""}…</div>`;
  try {
    const res = await apiJson("/api/audio/tts/config", {
      method: "POST",
      body: JSON.stringify({
        engine,
        voice,
        speed,
        supertonic_steps: steps,
        restart_orchestrator: restartOrch,
      }),
    });
    globalTtsConfigCache = res;
    updateChatGlobalTtsPill(res);
    const activePill = $("#tts-global-active-pill");
    if (activePill) {
      activePill.textContent = `Aktywny globalnie: ${res.engine} • ${res.voice} • ${formatTtsSpeed(res.speed ?? speed)}${res.engine === "supertonic-3" ? ` (${res.supertonic_steps} kroków)` : ""}`;
    }
    if (out) {
      out.innerHTML = `<div class="alert alert-ok">
        ✅ Zapisano globalny syntezator TTS: <strong>${esc(res.engine)} • ${esc(res.voice)} • ${esc(formatTtsSpeed(res.speed ?? speed))}</strong>${res.engine === "supertonic-3" ? ` (${res.supertonic_steps} kroków)` : ""}.
        ${res.orchestrator_restarted ? " Kontener <code>orchestrator</code> został zrestartowany i korzysta już z nowego głosu." : " Zastosowano w Panelu Admina (zrestartuj orchestrator, aby odświeżyć głośniki w domu)."}
      </div>`;
    }
    showToast(`Globalny TTS ustawiony na ${res.engine}: ${res.voice} (${formatTtsSpeed(res.speed ?? speed)})`);
    await loadConfig();
  } catch (err) {
    if (out) out.innerHTML = `<div class="alert alert-err">Błąd zapisu globalnego TTS: ${esc(err.message)}</div>`;
    showToast(`Błąd zapisu TTS: ${err.message}`, true);
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function loadConfig() {
  const [data] = await Promise.all([
    apiJson("/api/config"),
    loadGlobalTtsConfig({ silent: true }),
  ]);
  const groups = {};
  for (const item of data.items || []) {
    (groups[item.group] ||= []).push(item);
  }
  $("#config-groups").innerHTML = Object.entries(groups).map(([grp, items]) => {
    const fields = items.map((it) => {
      const badge = it.is_set ? '<span class="pill pill-ok">ustawione</span>' : '<span class="pill pill-muted">puste</span>';
      const dis = it.editable ? "" : "disabled";
      return `<label class="mt-8" style="display:block">
        <div class="kv-row" style="border:none;padding:0;margin-bottom:3px">
          <span class="kv-key">${esc(it.label)} <code>${esc(it.key)}</code></span>${badge}
        </div>
        <input type="text" class="cfg-input" data-key="${esc(it.key)}" value="${esc(it.value)}" placeholder="${it.secret ? "Wklej nowy token aby zmienić…" : ""}" ${dis} />
      </label>`;
    }).join("");
    return `<div class="card"><div class="card-header"><h2>${GROUP_TITLES[grp] || grp}</h2></div>${fields}</div>`;
  }).join("");
}

async function saveConfig() {
  const updates = {};
  $$(".cfg-input:not(:disabled)").forEach((inp) => {
    updates[inp.dataset.key] = inp.value;
  });
  const res = await apiJson("/api/config", { method: "POST", body: JSON.stringify({ updates }) });
  const msg = res.updated.length
    ? `Zapisano klucze w .env: ${res.updated.join(", ")}`
    : "Brak zmienionych wartości.";
  $("#config-status").innerHTML = `<div class="alert alert-ok">${esc(msg)}</div>`;
  showToast(msg);
  await loadConfig();
}

// ---------------------------------------------------------------------------
// TAB 6: AUDIT & DOCKER LOGS
// ---------------------------------------------------------------------------

async function loadAudit() {
  const a = await apiJson("/api/audit?limit=40");
  if (typeof a.debug_mode === "boolean") setDebugModeUI(a.debug_mode);
  const vTbody = $("#audit-vault-tbody");
  if (vTbody && a.debug_mode) {
    vTbody.innerHTML = (a.vault_access_log || []).map((r) => {
      const who = r.accessor || r.requester || "—";
      const owner = r.owner_id || r.vault_owner || "";
      const recType = r.record_type || "fact";
      const recId = r.record_id ?? r.fact_id;
      const purpose = r.purpose || r.mode || "—";
      return `<tr>
      <td>${fmtTime(r.ts)}</td>
      <td>${personLinkPillHtml(who, { plainStrong: true })}</td>
      <td>${scopePillHtml(owner ? `PRIVATE:${owner}` : "PRIVATE")}${owner ? ` ${personLinkPillHtml(owner)}` : ""}</td>
      <td><code>${esc(recType)}</code> ${recId != null ? `#${esc(recId)}` : ""}</td>
      <td><code>${esc(r.channel || "—")}</code></td>
      <td><span class="pill pill-blue">${esc(purpose)}</span></td>
    </tr>`;
    }).join("") || '<tr><td colspan="6" class="muted-note">Brak wpisów dostępu do sejfów</td></tr>';
  }
  $("#audit-egress-tbody").innerHTML = (a.egress_log || []).map((r) => `<tr>
    <td>${fmtTime(r.ts)}</td>
    <td><strong>${esc(r.destination)}</strong><div class="muted-note">${esc(r.model)}</div></td>
    <td><code>${esc(r.purpose)}</code></td>
    <td>${esc(r.bytes)} B</td>
    <td>${r.blocked ? `<span class="pill pill-err">BLOK (${esc(r.block_reason)})</span>` : '<span class="pill pill-ok">OK</span>'}</td>
  </tr>`).join("") || '<tr><td colspan="5" class="muted-note">Brak wyjść do chmury</td></tr>';

  $("#audit-actions-tbody").innerHTML = (a.actions_log || []).map((r) => `<tr>
    <td>${fmtTime(r.ts)}</td><td>${personLinkPillHtml(r.requester || "?")}</td>
    <td><code>${esc(r.tool)}</code></td><td>${esc(r.result)}</td>
    <td>${r.blocked ? '<span class="pill pill-err">HARD BLOCK</span>' : '<span class="pill pill-ok">OK</span>'}</td>
  </tr>`).join("") || '<tr><td colspan="5" class="muted-note">Brak akcji HA</td></tr>';

  $("#audit-jobs-tbody").innerHTML = (a.kb_jobs || []).map((r) => `<tr>
    <td>#${r.job_id}</td><td><code>${esc(r.kind)}</code></td>
    <td>${fmtTime(r.started_at)}</td><td>${fmtTime(r.finished_at)}</td>
    <td>${r.lookback_days}</td>
    <td><span class="pill ${r.status === "ok" || r.status === "done" ? "pill-ok" : "pill-warn"}">${esc(r.status)}</span></td>
    <td><code>${esc(JSON.stringify(r.stats))}</code></td>
  </tr>`).join("") || '<tr><td colspan="7" class="muted-note">Brak wpisów dreaming</td></tr>';
}

function renderFilteredDockerLogs() {
  const pre = $("#docker-logs-pre");
  if (!pre) return;
  const q = ($("#log-filter")?.value || "").trim().toLowerCase();
  const allLines = (dockerLogsRawCache || "").split("\n");
  const filtered = q ? allLines.filter((ln) => ln.toLowerCase().includes(q)) : allLines;
  const nonEmptyAll = allLines.filter((l) => l.length > 0).length;
  const nonEmptyFilt = filtered.filter((l) => l.length > 0).length;
  const cntEl = $("#log-line-count");
  if (cntEl) cntEl.textContent = q ? `${nonEmptyFilt}/${nonEmptyAll} linii` : `${nonEmptyAll} linii`;
  if (window.AlfredExt?.renderColorizedLogs && filtered.length) {
    pre.innerHTML = window.AlfredExt.renderColorizedLogs(filtered);
  } else {
    pre.textContent = filtered.join("\n") || (q ? "(brak pasujących linii)" : "(puste logi)");
  }
  pre.scrollTop = pre.scrollHeight;
}

async function loadDockerLogs(svc) {
  const sel = $("#log-service");
  const service = svc || sel?.value || "orchestrator";
  const tail = Number($("#log-tail")?.value || 100);
  if (sel) sel.value = service;
  $$(".log-svc-chip").forEach((ch) => ch.classList.toggle("active", ch.dataset.quickLogSvc === service));
  try { sessionStorage.setItem("alfred_log_service", service); } catch {}
  if (!dockerLogsRawCache && $("#docker-logs-pre")) {
    $("#docker-logs-pre").textContent = `Pobieram logi kontenera ${service}…`;
  }
  const data = await apiJson(`/api/docker/logs?service=${encodeURIComponent(service)}&tail=${tail}`);
  dockerLogsRawCache = data.logs || "";
  renderFilteredDockerLogs();
}

// ---------------------------------------------------------------------------
// Command Palette (Ctrl+K) & Collapsible Sidebar
// ---------------------------------------------------------------------------

function buildCommandPaletteItems(query) {
  const q = (query || "").trim().toLowerCase();
  const items = [
    { icon: "🏠", title: "Pulpit (Strona główna)", sub: "Dom na co dzień • Przegląd Alfreda, Nastrój 7d i Skrzynka decyzji", run: () => switchTab("home") },
    { icon: "💬", title: "Czat i Nasłuch (Split-View Debug + Replay)", sub: "Dom na co dzień • Pełny flow, STT/TTS, Biometria Auto", run: () => switchTab("chat") },
    { icon: "🔔", title: "Dzień i Proaktywność — Dzisiaj i Spotkania", sub: "Dom na co dzień • Tryb Domu (HA+HPS), Dojazd, Signal", run: () => switchTab("proactive", "today") },
    { icon: "🛒", title: "Lista zakupów (kategoria pamięci shopping)", sub: "Dom na co dzień • Produkty, sklepy, edycja w miejscu na Signal", run: () => switchTab("shopping") },
    { icon: "💰", title: "Wydatki i Budżet — Podsumowanie i Trend", sub: "Dom na co dzień • Zakupy vs Opłaty, kategorie, rozliczenie", run: () => switchTab("expenses", "overview") },
    { icon: "➕", title: "Dodaj wydatek / Skan (auto-kategoryzacja AI)", sub: "Wydatki i Budżet → Dodaj / Skanuj paragon, fakturę, PDF, paliwo", run: () => switchTab("expenses", "add") },
    { icon: "🛒", title: "Zakupy i wydatki (paragony, faktury, potwierdzenia)", sub: "Wydatki i Budżet → Zakupy i wydatki", run: () => switchTab("expenses", "single") },
    { icon: "🧾", title: "Opłaty (cykliczne i jednorazowe rachunki)", sub: "Wydatki i Budżet → Opłaty", run: () => switchTab("expenses", "recurring") },
    { icon: "🚗", title: "Pojazdy (samochody, motocykle, paliwo, serwis, OC/AC)", sub: "Wydatki i Budżet → Pojazdy", run: () => switchTab("expenses", "vehicles") },
    { icon: "⚡", title: "Analiza mediów — Gaz, zużycie m³/kWh i trend r/r", sub: "Wydatki i Budżet → Analiza mediów (wykres z cieniem roku wcześniej)", run: () => switchTab("expenses", "utilities") },
    { icon: "🔗", title: "Połączone konta (Lidl, Biedronka, Rossmann, myORLEN)", sub: "Źródła i Integracje → Połączone konta (auto-sync, backfill, gaz)", run: () => switchTab("accounts", "list") },
    { icon: "➕", title: "Podłącz konto sklepu lub mediów (Lidl / Biedronka / Rossmann / myORLEN)", sub: "Źródła i Integracje → Połączone konta → Podłącz / Edytuj", run: () => switchTab("accounts", "connect") },
    { icon: "📥", title: "Import plików e-paragonów i faktur (JSON / HTML)", sub: "Źródła i Integracje → Połączone konta → Import plików", run: () => switchTab("accounts", "import") },
    { icon: "🎙️", title: "Strefy domu i Audio (Dell Wyse)", sub: "Dzień i Proaktywność → Strefy domu", run: () => switchTab("proactive", "zones") },
    { icon: "📍", title: "Znane miejsca i kalendarze ICS", sub: "Dzień i Proaktywność → Miejsca i Kalendarze", run: () => switchTab("proactive", "places") },
    { icon: "📬", title: "Skrzynka wiedzy (L3 / Konflikty / KG / Higiena)", sub: "Wiedza i Pamięć → Skrzynka wiedzy", run: () => switchTab("memory", "inbox") },
    { icon: "🧠", title: "Przeglądarka pamięci (L1 / L2 / L3 / Sejfy)", sub: "Wiedza i Pamięć → Przeglądarka", run: () => switchTab("memory", "browser") },
    { icon: "🕸️", title: "Graf Wiedzy (KG — Timeline + Ego-Graph)", sub: "Wiedza i Pamięć → Graf Wiedzy", run: () => switchTab("memory", "kg") },
    { icon: "🌙", title: "Dreaming i Statystyki pamięci", sub: "Wiedza i Pamięć → Dreaming", run: () => switchTab("memory", "dreaming") },
    { icon: "👥", title: "Ludzie i Głos — Katalog osób (Karta 360°)", sub: "Wiedza i Ludzie • Telefony, Messenger, scalanie", run: () => switchTab("persons", "directory") },
    { icon: "🧬", title: "Biometria — Wzorce głosów (WAV)", sub: "Ludzie i Głos → Wzorce głosów", run: () => switchTab("persons", "voiceprints") },
    { icon: "🔎", title: "Biometria — Osoba#, Post factum i L1", sub: "Ludzie i Głos → Osoba# & Post factum", run: () => switchTab("persons", "clusters") },
    { icon: "💚", title: "Analiza sentymentu (+ Eksport .md / PDF)", sub: "Wiedza i Ludzie • Dom (L1), 1:1 domowników, grupy", run: () => switchTab("sentiment", "dashboard") },
    { icon: "🎓", title: "Uczenie analizy sentymentu (przykłady + piaskownica)", sub: "Analiza sentymentu → Backfill, Model i Uczenie", run: () => switchTab("sentiment", "settings") },
    { icon: "📱", title: "Komunikatory — Konta i Parowanie", sub: "Źródła i Integracje • WhatsApp, Messenger, Signal", run: () => switchTab("bridges", "accounts") },
    { icon: "🔐", title: "Komunikatory — Zakresy (Sejf / Dom)", sub: "Źródła i Integracje • PRIVATE:* vs HOUSEHOLD", run: () => switchTab("bridges", "scopes") },
    { icon: "💬", title: "Komunikatory — Signal Bot (1:1 i Grupy)", sub: "Źródła i Integracje • Ustawienia i grupy Signal", run: () => switchTab("bridges", "signal") },
    { icon: "📅", title: "Kalendarze — Google Calendar R/W i ICS (wiele kalendarzy)", sub: "Źródła i Integracje • Prywatne, służbowy, wspólny z Martą", run: () => switchTab("calendars", "sources") },
    { icon: "🔑", title: "Kalendarze — Konta Google (OAuth2 / Service Account)", sub: "Źródła i Integracje → Kalendarze", run: () => switchTab("calendars", "accounts") },
    { icon: "🗓️", title: "Kalendarze — Nadchodzące wydarzenia i Dodaj wydarzenie", sub: "Źródła i Integracje → Kalendarze", run: () => switchTab("calendars", "events") },
    { icon: "📊", title: "System — Stan, Zasoby, Kontenery i Testy", sub: "System • CPU/NUMA/RAM, Docker, Golden Prompts", run: () => switchTab("system", "telemetry") },
    { icon: "🎙️", title: "Globalne modele STT (Pass 1 / Pass 2 / Głosówki)", sub: "System → Modele AI, STT, TTS, Router i MCP", run: () => switchTab("system", "models") },
    { icon: "🔌", title: "Serwer MCP pamięci Alfreda (JSON-RPC 2.0)", sub: "System → Modele AI, STT, TTS, Router i MCP", run: () => switchTab("system", "models") },
    { icon: "🎧", title: "Porównywarka A/B syntezatorów TTS & Globalny Głos", sub: "System → Modele AI, STT, TTS, Router i MCP", run: () => switchTab("system", "models") },
    { icon: "🧭", title: "Edytor przykładów Routera E5", sub: "System → Modele AI, STT, TTS, Router i MCP", run: () => switchTab("system", "models") },
    { icon: "⏱️", title: "Kolejki, Harmonogram Cron i Priorytety P0/P1/P2", sub: "System → Kolejki i Harmonogram", run: () => switchTab("system", "jobs") },
    { icon: "⚙️", title: "Konfiguracja .env, Backup i Safety Undo", sub: "System → Konfiguracja i Backup", run: () => switchTab("system", "config") },
    { icon: "📜", title: "Audyt, Logi kontenerów i Prywatność PII", sub: "System → Audyt i Logi", run: () => switchTab("system", "audit") },
    { icon: "🗑️", title: "Usuwanie danych / Reset", sub: "System → Usuwanie danych", run: () => switchTab("system", "cleanup") },
    { icon: "↻", title: "Odśwież bieżącą zakładkę", sub: "Akcja", run: () => refreshActiveTab() },
    { icon: "⚡", title: "Uruchom Dreaming: L1 → L2", sub: "Wiedza i Pamięć • Gemma-4-12B", run: () => { switchTab("memory", "dreaming"); $("#btn-dream-l1-l2")?.click(); } },
    { icon: "📥", title: "Przejdź do Backfillu czatów", sub: "Komunikatory • 0 duplikatów", run: () => { switchTab("bridges", "backfill"); setTimeout(() => $("#bf-days")?.focus(), 80); } },
    { icon: "⛶", title: "Graf Wiedzy — Pełny ekran", sub: "Wiedza i Pamięć → Graf Wiedzy", run: () => { switchTab("memory", "kg"); setTimeout(() => $("#btn-kg-fullscreen")?.click(), 120); } },
    { icon: "◧", title: "Zwiń / rozwiń pasek boczny", sub: "Widok (Ctrl+B)", run: () => $("#btn-toggle-sidebar")?.click() },
    ...(window.AlfredExt?.extraPaletteItems?.() || []),
  ];
  for (const p of (personsCache || []).slice(0, 150)) {
    const subParts = [
      p.relation,
      p.phone_number || "",
      ...(p.messenger_names || []).slice(0, 2),
      ...(p.aliases || []).slice(0, 2),
      (p.message_counts?.total || 0) > 0 ? `${p.message_counts.total} wiad.` : "",
    ].filter(Boolean).join(" • ");
    items.push({
      icon: "👤",
      title: `Osoba: ${p.display_name} (${p.person_id})`,
      sub: subParts || "Katalog osób",
      run: () => openPersonInDirectory(p.person_id),
    });
  }
  for (const e of (kgCache.entities || []).slice(0, 200)) {
    items.push({
      icon: "🎯",
      title: `KG: ${e.name}`,
      sub: `${e.kind}${e.aliases?.length ? " • " + e.aliases.slice(0, 3).join(", ") : ""}`,
      run: async () => {
        if (activeTab !== "kg") {
          switchTab("kg");
          await loadKG();
        }
        ensureKgExplorer()?.flyToNode(e.name);
      },
    });
  }
  if (!q) return items.slice(0, 12);
  return items.filter((it) => `${it.title} ${it.sub}`.toLowerCase().includes(q)).slice(0, 14);
}

function renderCommandPalette() {
  const list = $("#cmd-results");
  if (!list) return;
  cmdPaletteItems = buildCommandPaletteItems($("#cmd-input")?.value || "");
  if (cmdPaletteIdx >= cmdPaletteItems.length) cmdPaletteIdx = 0;
  list.innerHTML = cmdPaletteItems.map((it, idx) =>
    `<button type="button" class="cmd-item ${idx === cmdPaletteIdx ? "active" : ""}" data-cmd-idx="${idx}">
      <span>${it.icon} <strong>${esc(it.title)}</strong></span>
      <span class="cmd-item-sub">${esc(it.sub)}</span>
    </button>`
  ).join("") || '<div class="muted-note" style="padding:12px">Brak pasujących poleceń lub encji.</div>';
}

function openCommandPalette() {
  const modal = $("#cmd-palette");
  const inp = $("#cmd-input");
  if (!modal || !inp) return;
  modal.classList.remove("hidden");
  inp.value = "";
  cmdPaletteIdx = 0;
  renderCommandPalette();
  inp.focus();
  if (!personsCache.length) {
    loadPersonsDirectorySilent().then(() => {
      if (!modal.classList.contains("hidden")) renderCommandPalette();
    });
  }
  if (!kgCache.entities.length) {
    apiJson("/api/kg?limit=250").then((d) => {
      kgCache = { entities: d.entities || [], relations: d.relations || [] };
      if (!modal.classList.contains("hidden")) renderCommandPalette();
    }).catch(() => {});
  }
}

function closeCommandPalette() {
  $("#cmd-palette")?.classList.add("hidden");
}

// ---------------------------------------------------------------------------
// TAB 12: SENTIMENT ANALYSIS (100% LOCAL: HOME VOICE L1 + CHAT ARCHIVES)
// ---------------------------------------------------------------------------

function sentScoreColor(score) {
  const s = Number(score || 0);
  if (s >= 0.18) return "#22c55e";
  if (s <= -0.18) return "#f43f5e";
  return "#94a3b8";
}

function sentLabelBadgeHtml(label, score) {
  const s = Number(score || 0);
  const sTxt = `${s >= 0 ? "+" : ""}${s.toFixed(2)}`;
  if (label === "positive") return `<span class="pill pill-ok">😊 Pozytywny (${sTxt})</span>`;
  if (label === "negative") return `<span class="pill pill-err">⚡ Napięty (${sTxt})</span>`;
  return `<span class="pill pill-muted">⚖️ Neutralny (${sTxt})</span>`;
}

function sentCatBadgeHtml(cat) {
  if (cat === "residents_dm") return '<span class="pill pill-ok">💑 1:1 domowników</span>';
  if (cat === "home_voice") return '<span class="pill pill-blue">🏠 W domu (L1)</span>';
  if (cat === "group_chats") return '<span class="pill pill-purple">👥 Grupowy</span>';
  return '<span class="pill pill-muted">👤 Inny 1:1</span>';
}

function sentMeterHtml(score) {
  const s = Math.max(-1, Math.min(1, Number(score || 0)));
  const col = sentScoreColor(s);
  const wPct = Math.round(Math.abs(s) * 50);
  const leftPct = s >= 0 ? 50 : 50 - wPct;
  const sTxt = `${s >= 0 ? "+" : ""}${s.toFixed(2)}`;
  return `<span class="sent-meter">
    <span class="sent-meter-track">
      <span class="sent-meter-mid"></span>
      <span class="sent-meter-fill" style="left:${leftPct}%;width:${Math.max(2, wPct)}%;background:${col}"></span>
    </span>
    <strong style="color:${col};font-size:12px">${sTxt}</strong>
  </span>`;
}

function sentArcBadgeHtml(arc, openSc, closeSc, turnCount) {
  const map = {
    resolution_positive: ["📉→📈 Napięcie → uspokojenie", "pill-ok"],
    escalation: ["📈→📉 Eskalacja napięcia", "pill-err"],
    sustained_positive: ["☀️ Stabilnie ciepły", "pill-ok"],
    sustained_negative: ["⛈️ Utrzymujące się napięcie", "pill-err"],
    mixed_dynamic: ["🌊 Zmienna dynamika", "pill-warn"],
    steady_neutral: ["⚖️ Rzeczowy", "pill-muted"],
  };
  const [lbl, cls] = map[arc] || map.steady_neutral;
  const deltaPart = (Number(turnCount || 1) >= 2 && Math.abs(Number(closeSc || 0) - Number(openSc || 0)) >= 0.14)
    ? ` (${Number(openSc) >= 0 ? "+" : ""}${Number(openSc).toFixed(2)}→${Number(closeSc) >= 0 ? "+" : ""}${Number(closeSc).toFixed(2)})`
    : "";
  return `<span class="pill ${cls}" title="Przebieg emocji w trakcie wątku">${lbl}${deltaPart}</span>`;
}

function getSentimentQueryParams() {
  const dateFrom = ($("#sent-date-from")?.value || "").trim();
  const dateTo = ($("#sent-date-to")?.value || "").trim();
  return {
    category: sentimentActiveCat || "all",
    view: sentimentActiveView || "threads",
    days: Number($("#sent-days")?.value ?? 90),
    date_from: dateFrom,
    date_to: dateTo,
    platform: ($("#sent-platform")?.value || "").trim(),
    chat_id: ($("#sent-chat")?.value || "").trim(),
    speaker: ($("#sent-speaker")?.value || "").trim(),
    label: ($("#sent-label")?.value || "").trim(),
    arc: ($("#sent-arc")?.value || "").trim(),
    override_filter: ($("#sent-override-filter")?.value || "").trim(),
    sort: (sentimentHeaderSortOverride || $("#sent-sort")?.value || "date_desc").trim(),
    q: ($("#sent-q")?.value || "").trim(),
  };
}

function sentQueryString(params, extra = {}) {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries({ ...params, ...extra })) {
    if (v !== "" && v !== null && v !== undefined) qs.set(k, String(v));
  }
  return qs.toString();
}

function highlightSearchTextHtml(text, query) {
  const baseHtml = renderTextWithKnownPersonsHtml(text || "");
  const q = (query || "").trim();
  if (!q || q.length < 2) return baseHtml;
  const escapedQ = q.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const re = new RegExp(`(${escapedQ})`, "gi");
  // Highlight only text outside HTML tags
  return baseHtml.replace(/(<[^>]+>)|([^<]+)/g, (m, tag, txt) => (tag ? tag : txt.replace(re, '<mark class="sent-hl">$1</mark>')));
}

const SENT_CAT_LABELS = {
  all: "🌐 Wszystkie źródła",
  residents_dm: "💑 Czaty 1:1 domowników",
  home_voice: "🏠 Wypowiedzi w domu (L1)",
  group_chats: "👥 Czaty grupowe",
  other_dm: "👤 Pozostałe czaty 1:1",
};
const SENT_PLAT_LABELS = {
  voice: "🏠 Mikrofony (L1)",
  whatsapp: "💚 WhatsApp",
  messenger: "💙 Messenger",
  signal: "💬 Signal",
};
const SENT_LABEL_LABELS = {
  positive: "😊 Pozytywne",
  neutral: "⚖️ Neutralne",
  negative: "⚡ Napięte / negatywne",
};
const SENT_ARC_LABELS = {
  resolution_positive: "📉→📈 Napięcie → uspokojenie",
  escalation: "📈→📉 Eskalacja napięcia",
  sustained_positive: "☀️ Stabilnie ciepłe",
  sustained_negative: "⛈️ Utrzymujące się napięcie",
  mixed_dynamic: "🌊 Zmienna dynamika",
  steady_neutral: "⚖️ Rzeczowe / organizacyjne",
};
const SENT_OVERRIDE_LABELS = {
  manual: "✍️ Ręcznie zmienione",
  context_adjusted: "🎯 Skorygowane kontekstem",
  auto: "🤖 Automatyczne",
};
const SENT_SORT_LABELS = {
  date_desc: "Najnowsze",
  date_asc: "Najstarsze",
  score_asc: "Najbardziej napięte",
  score_desc: "Najbardziej pozytywne",
  msgs_desc: "Najdłuższe wątki",
};
const SENT_DAYS_LABELS = {
  1: "Ostatnie 24 h",
  7: "Ostatnie 7 dni",
  30: "Ostatnie 30 dni",
  90: "Ostatnie 90 dni",
  365: "Ostatni rok (365 dni)",
  0: "Cała historia",
};

function _sentCatDisplayLabel(catKey) {
  if (catKey === "residents_dm") {
    const dmLbl = document.querySelector('[data-sent-cat="residents_dm"] .sent-seg-lbl')?.textContent?.trim();
    if (dmLbl) return dmLbl;
  }
  return SENT_CAT_LABELS[catKey] || catKey || "🌐 Wszystkie źródła";
}

function _sentPeriodDisplayLabel(params) {
  if (params.date_from || params.date_to) {
    const df = params.date_from ? fmtDateOnly(params.date_from) : "…";
    const dt = params.date_to ? fmtDateOnly(params.date_to) : "dziś";
    return `📅 ${df} – ${dt}`;
  }
  return SENT_DAYS_LABELS[Number(params.days ?? 90)] || `Ostatnie ${params.days} dni`;
}

function syncSentimentPeriodUI() {
  const df = ($("#sent-date-from")?.value || "").trim();
  const dt = ($("#sent-date-to")?.value || "").trim();
  const hasCustom = Boolean(df || dt);
  const daysVal = String($("#sent-days")?.value ?? "90");
  const activeKey = hasCustom || sentimentCustomDatesOpen ? "custom" : daysVal;

  $$("#sent-period-pills [data-sent-period]").forEach((btn) => {
    const isAct = (btn.getAttribute("data-sent-period") || "") === activeKey;
    btn.classList.toggle("is-active", isAct);
    btn.setAttribute("aria-pressed", isAct ? "true" : "false");
  });
  const customWrap = $("#sent-custom-dates-wrap");
  if (customWrap) {
    customWrap.classList.toggle("hidden", !(hasCustom || sentimentCustomDatesOpen));
  }
}

function clearSingleSentimentFilter(filterKey, tokenVal = "") {
  const removeTokenFromSelect = (selId, tok) => {
    const el = $(selId);
    if (!el) return;
    if (!tok) {
      el.value = "";
    } else if (window.AlfredListKit?.splitMultiFilter) {
      const rest = window.AlfredListKit.splitMultiFilter(el.value).filter((x) => x !== tok);
      if (window.AlfredListKit.restoreSelectValue) {
        window.AlfredListKit.restoreSelectValue(el, rest.join(","), "");
      } else {
        el.value = rest.join(",");
      }
    } else {
      el.value = "";
    }
    if (window.AlfredListKit?.syncMultiFilter) window.AlfredListKit.syncMultiFilter(selId);
  };

  if (filterKey === "category") {
    sentimentActiveCat = "all";
  } else if (filterKey === "dates") {
    sentimentCustomDatesOpen = false;
    if ($("#sent-date-from")) $("#sent-date-from").value = "";
    if ($("#sent-date-to")) $("#sent-date-to").value = "";
    if ($("#sent-days")) $("#sent-days").value = "90";
    syncSentimentPeriodUI();
  } else if (filterKey === "days") {
    if ($("#sent-days")) $("#sent-days").value = "90";
    syncSentimentPeriodUI();
  } else if (filterKey === "platform") {
    removeTokenFromSelect("#sent-platform", tokenVal);
  } else if (filterKey === "chat") {
    removeTokenFromSelect("#sent-chat", tokenVal);
  } else if (filterKey === "speaker") {
    removeTokenFromSelect("#sent-speaker", tokenVal);
  } else if (filterKey === "label") {
    removeTokenFromSelect("#sent-label", tokenVal);
  } else if (filterKey === "arc") {
    removeTokenFromSelect("#sent-arc", tokenVal);
  } else if (filterKey === "override") {
    removeTokenFromSelect("#sent-override-filter", tokenVal);
  } else if (filterKey === "q") {
    if ($("#sent-q")) $("#sent-q").value = "";
  } else if (filterKey === "sort") {
    if ($("#sent-sort")) $("#sent-sort").value = "date_desc";
    sentimentHeaderSortOverride = "";
    window.AlfredListKit?.getEnhanced?.("sent-items-tbody")?.sortHandle?.clearSort?.();
  }
}

function updateSentimentActiveFilterChips(params, summaryOverride = null) {
  const wrap = $("#sent-active-filters");
  const resetBtn = $("#btn-sent-reset-filters");
  const scopeSummaryEl = $("#sent-scope-summary");
  const narScopePill = $("#sent-narrative-scope-pill");
  const spBadge = $("#sent-speakers-filter-badge");
  const chBadge = $("#sent-chats-filter-badge");

  syncSentimentPeriodUI();

  // Toggle .is-active visual highlight on every individual filter field
  const fieldActiveMap = {
    platform: Boolean(params.platform),
    chat: Boolean(params.chat_id),
    speaker: Boolean(params.speaker),
    label: Boolean(params.label),
    arc: Boolean(params.arc),
    override: Boolean(params.override_filter),
    q: Boolean(params.q),
    sort: Boolean(params.sort && params.sort !== "date_desc"),
  };
  Object.entries(fieldActiveMap).forEach(([fk, isOn]) => {
    const fld = document.querySelector(`.sent-filter-field[data-sent-field="${fk}"]`);
    if (fld) fld.classList.toggle("is-active", isOn);
  });

  const splitToks = (raw) => (window.AlfredListKit?.splitMultiFilter ? window.AlfredListKit.splitMultiFilter(raw) : (raw ? [raw] : []));
  const chips = [];

  if (params.category && params.category !== "all") {
    chips.push({ key: "category", val: "", text: _sentCatDisplayLabel(params.category), subtab: "" });
  }
  if (params.date_from || params.date_to) {
    chips.push({ key: "dates", val: "", text: _sentPeriodDisplayLabel(params), subtab: "" });
  } else if (Number(params.days ?? 90) !== 90) {
    chips.push({ key: "days", val: "", text: `📅 ${_sentPeriodDisplayLabel(params)}`, subtab: "" });
  }
  if (params.platform) {
    for (const tok of splitToks(params.platform)) {
      chips.push({ key: "platform", val: tok, text: `Kanał: ${SENT_PLAT_LABELS[tok] || tok}`, subtab: "" });
    }
  }
  const chatLabels = [];
  if (params.chat_id) {
    for (const tok of splitToks(params.chat_id)) {
      const opt = $(`#sent-chat option[value="${CSS.escape(tok)}"]`);
      const lbl = opt ? opt.textContent.trim() : tok;
      chatLabels.push({ tok, lbl });
      chips.push({ key: "chat", val: tok, text: `Czat: ${lbl}`, subtab: "" });
    }
  }
  const speakerLabels = [];
  if (params.speaker) {
    for (const tok of splitToks(params.speaker)) {
      const opt = $(`#sent-speaker option[value="${CSS.escape(tok)}"]`);
      const lbl = opt ? opt.textContent.replace(/\s*\(\d+\)\s*$/, "").trim() : tok;
      speakerLabels.push({ tok, lbl });
      chips.push({ key: "speaker", val: tok, text: `Osoba: ${lbl}`, subtab: "" });
    }
  }
  if (params.label) {
    for (const tok of splitToks(params.label)) {
      chips.push({ key: "label", val: tok, text: `Sentyment: ${SENT_LABEL_LABELS[tok] || tok}`, subtab: "" });
    }
  }
  if (params.arc) {
    for (const tok of splitToks(params.arc)) {
      chips.push({ key: "arc", val: tok, text: `Przebieg: ${SENT_ARC_LABELS[tok] || tok}`, subtab: "Wątki" });
    }
  }
  if (params.override_filter) {
    for (const tok of splitToks(params.override_filter)) {
      chips.push({ key: "override", val: tok, text: `Ocena: ${SENT_OVERRIDE_LABELS[tok] || tok}`, subtab: "Wątki" });
    }
  }
  if (params.q) {
    chips.push({ key: "q", val: "", text: `🔍 „${params.q}”`, subtab: "Wątki" });
  }
  if (params.sort && params.sort !== "date_desc") {
    chips.push({ key: "sort", val: "", text: `Sort: ${SENT_SORT_LABELS[params.sort] || params.sort}`, subtab: "Wątki" });
  }

  // Live human-readable Scope Summary (always visible on Dashboard & Threads!)
  const sum = summaryOverride || sentimentLastOverview?.summary || null;
  const catShort = _sentCatDisplayLabel(params.category || "all");
  const periodShort = _sentPeriodDisplayLabel(params);
  const modeShort = (params.view || "threads") === "threads" ? "Wątki" : "Wiadomości";
  const countPart = sum
    ? (params.view === "messages"
        ? ` • <strong>${sum.total ?? 0}</strong> wiad. (${sum.threads_total ?? 0} wątków)`
        : ` • <strong>${sum.threads_total ?? sum.total ?? 0}</strong> wątków (${sum.messages_total ?? 0} wiad.)`)
    : "";

  if (scopeSummaryEl) {
    scopeSummaryEl.innerHTML =
      `Pokazuję: <strong>${esc(catShort)}</strong> • <strong>${esc(periodShort)}</strong> • <span class="muted-note">${esc(modeShort)}</span>${countPart}`;
  }
  if (narScopePill) {
    const narBits = [catShort, periodShort];
    if (speakerLabels.length) narBits.push(`👤 ${speakerLabels.map((x) => x.lbl).join(", ")}`);
    if (chatLabels.length) narBits.push(`💬 ${chatLabels.map((x) => x.lbl.replace(/^[^\w\p{L}]+/u, "")).join(", ")}`);
    if (params.label) narBits.push(splitToks(params.label).map((t) => SENT_LABEL_LABELS[t] || t).join(", "));
    narScopePill.textContent = narBits.join(" • ");
  }

  // Header active-filter badges on Breakdown cards ("Wg osób" & "Wg czatów")
  if (spBadge) {
    spBadge.innerHTML = speakerLabels.length
      ? speakerLabels
          .map(
            (x) =>
              `<button type="button" class="sent-active-chip" data-sent-clear-filter="speaker" data-sent-clear-val="${esc(x.tok)}" title="Kliknij, aby usunąć filtr osoby"><span>✓ ${esc(x.lbl)}</span><span class="sent-chip-x" aria-hidden="true">×</span></button>`
          )
          .join("")
      : "";
  }
  if (chBadge) {
    chBadge.innerHTML = chatLabels.length
      ? chatLabels
          .map(
            (x) =>
              `<button type="button" class="sent-active-chip" data-sent-clear-filter="chat" data-sent-clear-val="${esc(x.tok)}" title="Kliknij, aby usunąć filtr czatu"><span>✓ ${esc(x.lbl)}</span><span class="sent-chip-x" aria-hidden="true">×</span></button>`
          )
          .join("")
      : "";
  }

  if (resetBtn) {
    resetBtn.classList.toggle("hidden", chips.length === 0);
    if (chips.length > 0) {
      resetBtn.textContent = `✖ Wyczyść filtry (${chips.length})`;
    }
  }
  if (wrap) {
    if (chips.length) {
      wrap.innerHTML = chips
        .map((c) => {
          const tag = c.subtab ? `<span class="sent-chip-origin">${esc(c.subtab)}</span>` : "";
          return `<button type="button" class="sent-active-chip" data-sent-clear-filter="${esc(c.key)}" data-sent-clear-val="${esc(c.val)}" title="Kliknij, aby usunąć ten filtr">${tag}<span>${esc(c.text)}</span><span class="sent-chip-x" aria-hidden="true">×</span></button>`;
        })
        .join("");
      wrap.classList.remove("hidden");
    } else {
      wrap.innerHTML = "";
      wrap.classList.add("hidden");
    }
  }
}

function buildSentimentThreadRowHtml(th, query) {
  sentimentRowCache.threads.set(th.thread_key, th);
  const parts = (th.participants || []).slice(0, 3).map((p) =>
    p.speaker_id
      ? personLinkPillHtml(p.speaker_id, { label: p.speaker_name })
      : `<span class="pill pill-muted">${esc(p.speaker_name)}</span>`
  ).join(" ");
  const extraP = (th.participants || []).length > 3
    ? ` <span class="muted-note">+${th.participants.length - 3}</span>`
    : "";
  const emosHtml = (th.emotions || []).map((em) => `<span class="pill pill-muted">${esc(em)}</span>`).join(" ");
  const thrBtn = th.source_kind === "message"
    ? ` <button type="button" class="btn btn-secondary btn-xs" data-open-chat-thread="${esc(th.platform)}" data-chat-id="${esc(th.chat_id)}" data-chat-name="${esc(th.chat_name)}" title="Otwórz cały czat">💬</button>`
    : "";
  const l2Badge = th.l2_session_id ? ' <span class="pill pill-purple" title="Powiązany z wątkiem pamięci L2">L2</span>' : "";
  const manualBadge = th.manual_override
    ? `<div class="mt-4"><span class="sent-manual-badge" title="${esc(th.manual_note || "Sentyment skorygowany ręcznie — chroniony przed nadpisaniem przez backfill")}">✍️ Ręcznie${th.manual_note ? `: ${esc(th.manual_note.slice(0, 38))}` : ""}</span></div>`
    : "";
  const expLabel = `▸ Rozwiń wiadomości (${th.message_count})`;
  const qbar = `<div class="sent-quick-edit" title="Szybka ręczna zmiana sentymentu wątku (1 klik) lub pełna edycja">
    <button type="button" class="sent-qbtn ${th.label === "positive" ? "is-active" : ""}" data-sent-quick-thread="${esc(th.thread_key)}" data-lbl="positive" title="Oznacz wątek jako pozytywny">😊</button>
    <button type="button" class="sent-qbtn ${th.label === "neutral" ? "is-active" : ""}" data-sent-quick-thread="${esc(th.thread_key)}" data-lbl="neutral" title="Oznacz wątek jako neutralny">⚖️</button>
    <button type="button" class="sent-qbtn ${th.label === "negative" ? "is-active" : ""}" data-sent-quick-thread="${esc(th.thread_key)}" data-lbl="negative" title="Oznacz wątek jako napięty">⚡</button>
    <button type="button" class="sent-qbtn" data-sent-edit-thread="${esc(th.thread_key)}" title="Otwórz pełny edytor sentymentu (wynik, emocje, przebieg, notatka)">✏️ Edytuj</button>
  </div>`;
  return `<tr>
    <td class="col-time">
      <div>${fmtTime(th.ended_at)}</div>
      <div class="dbg-pills mt-4"><span class="pill pill-blue">${th.message_count} wiad.</span>${l2Badge}</div>
    </td>
    <td>${sentCatBadgeHtml(th.category)}<div class="muted-note mt-4"><strong>${esc(th.chat_name || th.platform)}</strong>${thrBtn}</div></td>
    <td><div class="dbg-pills">${parts}${extraP}</div></td>
    <td>
      ${sentLabelBadgeHtml(th.label, th.score)}
      ${manualBadge}
      <div class="dbg-pills mt-4">${sentArcBadgeHtml(th.arc, th.opening_score, th.closing_score, th.turn_count)}</div>
      <div class="dbg-pills mt-4">${emosHtml}</div>
      ${qbar}
    </td>
    <td>
      <div class="sent-thread-topic">${highlightSearchTextHtml(th.topic || "Wątek rozmowy", query)}</div>
      <div class="sent-thread-dialogue">${highlightSearchTextHtml(th.dialogue_preview || "", query)}</div>
      <div class="sent-thread-note">${esc(th.context_note || "")}</div>
      <div class="mt-4">
        <button type="button" class="btn btn-secondary btn-xs" data-sent-expand-thread="${esc(th.thread_key)}" data-closed-label="${esc(expLabel)}">${esc(expLabel)}</button>
      </div>
      <div class="sent-turns-box hidden" data-sent-turns-box="${esc(th.thread_key)}"></div>
    </td>
  </tr>`;
}

function buildSentimentItemRowHtml(it, query) {
  sentimentRowCache.records.set(Number(it.sentiment_id), it);
  const spHtml = it.speaker_id
    ? personLinkPillHtml(it.speaker_id, { label: it.speaker_name })
    : `<strong>${esc(it.speaker_name)}</strong>`;
  const emosHtml = (it.emotions || []).map((em) => `<span class="pill pill-muted">${esc(em)}</span>`).join(" ");
  const thrBtn = it.source_kind === "message"
    ? ` <button type="button" class="btn btn-secondary btn-xs" data-open-chat-thread="${esc(it.platform)}" data-chat-id="${esc(it.chat_id)}" data-chat-name="${esc(it.chat_name)}" title="Podgląd czatu">💬</button>`
    : "";
  const rawStr = it.raw_score != null ? `${Number(it.raw_score) >= 0 ? "+" : ""}${Number(it.raw_score).toFixed(2)}` : null;
  const adjBadge = !it.manual_override && it.context_adjusted && rawStr !== null
    ? `<div class="mt-4"><span class="sent-ctx-badge" title="Bez kontekstu rozmowy ta pojedyncza wiadomość miała wynik ${rawStr}">🎯 skorygowano kontekstem (solo: ${rawStr})</span></div>`
    : "";
  const manualBadge = it.manual_override
    ? `<div class="mt-4"><span class="sent-manual-badge" title="${esc(it.manual_note || "Korekta ręczna użytkownika")}">✍️ Ręcznie${it.manual_note ? `: ${esc(it.manual_note.slice(0, 34))}` : ""}</span></div>`
    : "";
  const qbar = `<div class="sent-quick-edit" title="Szybka ręczna korekta tej wiadomości (automatycznie przeliczy wątek)">
    <button type="button" class="sent-qbtn ${it.label === "positive" ? "is-active" : ""}" data-sent-quick-record="${it.sentiment_id}" data-lbl="positive">😊</button>
    <button type="button" class="sent-qbtn ${it.label === "neutral" ? "is-active" : ""}" data-sent-quick-record="${it.sentiment_id}" data-lbl="neutral">⚖️</button>
    <button type="button" class="sent-qbtn ${it.label === "negative" ? "is-active" : ""}" data-sent-quick-record="${it.sentiment_id}" data-lbl="negative">⚡</button>
    <button type="button" class="sent-qbtn" data-sent-edit-record="${it.sentiment_id}">✏️ Edytuj</button>
  </div>`;
  return `<tr>
    <td class="col-time">${fmtTime(it.occurred_at)}</td>
    <td>${sentCatBadgeHtml(it.category)}<div class="muted-note mt-4"><strong>${esc(it.chat_name || it.platform)}</strong>${thrBtn}</div></td>
    <td>${spHtml}</td>
    <td>${sentLabelBadgeHtml(it.label, it.score)}${manualBadge}${adjBadge}<div class="dbg-pills mt-4">${emosHtml}</div>${qbar}</td>
    <td>${highlightSearchTextHtml(it.excerpt, query)}</td>
  </tr>`;
}

function renderSentimentSearchResults({ view, rows, totalMatched, hasMore, append = false, query = "", elapsedMs = null }) {
  const dTitle = $("#sent-drilldown-title");
  const dSub = $("#sent-drilldown-sub");
  const theadRow = $("#sent-items-thead-row");
  const itTbody = $("#sent-items-tbody");
  const pill = $("#sent-items-pill");
  const statusEl = $("#sent-search-status");
  const moreWrap = $("#sent-load-more-wrap");
  const moreBtn = $("#btn-sent-load-more");

  if (!append) {
    sentimentSearchState.rows = rows.slice();
  } else {
    sentimentSearchState.rows = sentimentSearchState.rows.concat(rows);
  }
  sentimentSearchState.totalMatched = totalMatched;
  sentimentSearchState.hasMore = !!hasMore;
  sentimentSearchState.offset = sentimentSearchState.rows.length;

  const shown = sentimentSearchState.rows.length;
  const isThreads = view === "threads";

  if (dTitle) {
    dTitle.textContent = isThreads
      ? "🧵 Ocenione wątki rozmów (analiza kontekstowa i edycja)"
      : "💬 Ocenione wypowiedzi i wiadomości (kontekst vs solo i edycja)";
  }
  if (dSub) {
    dSub.innerHTML = isThreads
      ? "Każdy wątek oceniany jest jako spójny dialog. Kliknij <strong>😊 / ⚖️ / ⚡</strong> albo <strong>✏️ Edytuj</strong>, aby ręcznie skorygować sentyment (korekty są chronione przed backfill-em)."
      : "Pojedyncze wypowiedzi/wiadomości z porównaniem oceny kontekstowej vs solo. Możesz ręcznie poprawić ocenę 1 klikiem lub w edytorze.";
  }
  if (theadRow) {
    theadRow.innerHTML = isThreads
      ? "<th>Czas / Skala</th><th>Źródło / Kategoria</th><th>Uczestnicy</th><th>Sentyment &amp; Ręczna korekta</th><th>Kontekst rozmowy i przebieg dialogu</th>"
      : "<th>Data</th><th>Źródło / Kategoria</th><th>Osoba</th><th>Sentyment &amp; Ręczna korekta</th><th>Fragment wypowiedzi / wiadomości</th>";
  }
  if (pill) {
    pill.textContent = `${shown} z ${totalMatched} ${isThreads ? "wątków" : "wiad."}`;
  }
  if (statusEl && elapsedMs !== null) {
    statusEl.textContent = `⚡ ${elapsedMs} ms • ${totalMatched} ${isThreads ? "wątków" : "wiad."}`;
    statusEl.className = "pill pill-ok";
  }
  if (itTbody) {
    const html = isThreads
      ? rows.map((th) => buildSentimentThreadRowHtml(th, query)).join("")
      : rows.map((it) => buildSentimentItemRowHtml(it, query)).join("");
    if (append) {
      itTbody.insertAdjacentHTML("beforeend", html);
    } else {
      itTbody.innerHTML = html || '<tr><td colspan="5" class="muted-note">Brak wyników dla aktywnych filtrów. Zmień kryteria wyszukiwania lub kliknij „✖ Wyczyść filtry”.</td></tr>';
    }
  }
  if (moreWrap && moreBtn) {
    const rem = Math.max(0, totalMatched - shown);
    moreWrap.classList.toggle("hidden", !hasMore || rem <= 0);
    moreBtn.disabled = false;
    moreBtn.textContent = `⬇️ Załaduj kolejne wyniki (pozostało: ${rem})`;
    if (hasMore && rem > 0 && window.AlfredListKit?.observeLoadMore) {
      window.AlfredListKit.observeLoadMore(moreBtn, () => {
        if (sentimentSearchState.hasMore && !moreBtn.disabled) {
          return runSentimentAsyncSearch({ append: true });
        }
      }, { rootMargin: "260px 0px" });
    }
  }
}

async function runSentimentAsyncSearch({ append = false } = {}) {
  if (sentimentSearchAbort) {
    try { sentimentSearchAbort.abort(); } catch {}
  }
  sentimentSearchAbort = new AbortController();
  const params = getSentimentQueryParams();
  updateSentimentActiveFilterChips(params);
  const offset = append ? sentimentSearchState.offset : 0;
  const limit = sentimentSearchState.limit || 40;
  const statusEl = $("#sent-search-status");
  if (statusEl) {
    statusEl.textContent = "⏳ Szukam…";
    statusEl.className = "pill pill-blue";
  }
  const moreBtn = $("#btn-sent-load-more");
  if (append && moreBtn) {
    moreBtn.disabled = true;
    moreBtn.textContent = "⏳ Ładuję kolejne wyniki…";
  }
  const loadingHost = !append ? "#sent-items-tbody" : null;
  if (loadingHost && window.AlfredListKit?.setLoading) {
    window.AlfredListKit.setLoading(loadingHost, true, { label: "⏳ Przeładowywanie wątków…" });
  }
  try {
    const data = await apiJson(
      `/api/sentiment/search?${sentQueryString(params, { limit, offset })}`,
      { signal: sentimentSearchAbort.signal }
    );
    const view = data.view || params.view || "threads";
    const rows = view === "threads" ? (data.threads || []) : (data.items || []);
    if (!append) {
      sentimentRowCache.threads.clear();
      sentimentRowCache.records.clear();
    }
    renderSentimentSearchResults({
      view,
      rows,
      totalMatched: Number(data.total_matched || 0),
      hasMore: !!data.has_more,
      append,
      query: params.q,
      elapsedMs: data.elapsed_ms ?? 0,
    });
  } catch (err) {
    if (err && err.name === "AbortError") return;
    if (statusEl) {
      statusEl.textContent = "❌ Błąd wyszukiwania";
      statusEl.className = "pill pill-err";
    }
    showToast(`Błąd wyszukiwania sentymentu: ${err.message}`, true);
  } finally {
    if (loadingHost && window.AlfredListKit?.setLoading) {
      window.AlfredListKit.setLoading(loadingHost, false);
    }
  }
}

function closeSentimentEditModal() {
  $("#sent-edit-modal")?.classList.add("hidden");
  sentimentEditCtx = null;
}

function syncSentimentEditModalVisuals() {
  if (!sentimentEditCtx) return;
  $$("#sent-edit-label-btns [data-sent-edit-lbl]").forEach((b) => {
    b.classList.toggle("btn-primary", b.getAttribute("data-sent-edit-lbl") === sentimentEditCtx.label);
  });
  const scEl = $("#sent-edit-score");
  const scVal = $("#sent-edit-score-val");
  if (scEl) scEl.value = String(Number(sentimentEditCtx.score || 0).toFixed(2));
  if (scVal) {
    const v = Number(sentimentEditCtx.score || 0);
    scVal.textContent = `${v >= 0 ? "+" : ""}${v.toFixed(2)}`;
    scVal.style.color = sentScoreColor(v);
  }
  const emoSet = new Set(sentimentEditCtx.emotions || []);
  $$("#sent-edit-emotions [data-sent-emo]").forEach((b) => {
    b.classList.toggle("btn-primary", emoSet.has(b.getAttribute("data-sent-emo")));
  });
}

function openSentimentEditModal(target, dataObj) {
  if (!dataObj) return;
  const isThread = target === "thread";
  sentimentEditCtx = {
    target,
    threadKey: dataObj.thread_key || "",
    sentimentId: dataObj.sentiment_id || null,
    label: dataObj.label || "neutral",
    score: Number(dataObj.score || 0),
    arc: dataObj.arc || "steady_neutral",
    emotions: Array.isArray(dataObj.emotions) ? dataObj.emotions.slice(0, 3) : [],
    manualOverride: !!dataObj.manual_override,
    manualNote: dataObj.manual_note || "",
  };
  if ($("#sent-edit-title")) {
    $("#sent-edit-title").textContent = isThread ? "✏️ Ręczna korekta sentymentu wątku" : "✏️ Ręczna korekta sentymentu wiadomości";
  }
  if ($("#sent-edit-subtitle")) {
    $("#sent-edit-subtitle").textContent = isThread
      ? `${dataObj.chat_name || dataObj.platform || ""} • ${dataObj.message_count || 1} wiad. • ${fmtTime(dataObj.ended_at)}`
      : `${dataObj.speaker_name || "?"} w ${dataObj.chat_name || dataObj.platform || ""} • ${fmtTime(dataObj.occurred_at)}`;
  }
  if ($("#sent-edit-preview")) {
    const txt = isThread ? `${dataObj.topic ? `${dataObj.topic} — ` : ""}${dataObj.dialogue_preview || ""}` : (dataObj.excerpt || "");
    $("#sent-edit-preview").textContent = txt || "(brak treści)";
  }
  if ($("#sent-edit-arc-wrap")) $("#sent-edit-arc-wrap").classList.toggle("hidden", !isThread);
  if (isThread && $("#sent-edit-arc")) $("#sent-edit-arc").value = sentimentEditCtx.arc;
  if ($("#sent-edit-note")) $("#sent-edit-note").value = sentimentEditCtx.manualNote;
  if ($("#sent-edit-custom-emo")) $("#sent-edit-custom-emo").value = "";
  const propChk = $("#sent-edit-prop");
  const propLbl = $("#sent-edit-prop-lbl");
  if (propChk && propLbl) {
    propChk.checked = !isThread; // Default true for message->recompute parent thread, false for thread->propagate turns
    propLbl.textContent = isThread
      ? "Zastosuj również jako kontekst do nieedytowanych wiadomości w tym wątku"
      : "Przelicz automatycznie średnią i przebieg wątku nadrzędnego";
  }
  if ($("#btn-sent-edit-reset")) {
    $("#btn-sent-edit-reset").classList.toggle("hidden", !sentimentEditCtx.manualOverride);
  }
  syncSentimentEditModalVisuals();
  $("#sent-edit-modal")?.classList.remove("hidden");
}

async function applyQuickSentimentOverride(target, idOrKey, label) {
  const defaultScore = label === "positive" ? 0.55 : (label === "negative" ? -0.55 : 0.0);
  if (target === "thread") {
    const r = await apiJson("/api/sentiment/thread/override", {
      method: "POST",
      body: JSON.stringify({ thread_key: idOrKey, label, score: defaultScore }),
    });
    const learnedTag = r?.learned_example_saved ? " • 🎓 nauczono silnik" : "";
    showToast(`✍️ Zmieniono sentyment wątku → ${label === "positive" ? "Pozytywny" : (label === "negative" ? "Napięty" : "Neutralny")}${learnedTag}`);
  } else {
    const r = await apiJson("/api/sentiment/record/override", {
      method: "POST",
      body: JSON.stringify({ sentiment_id: Number(idOrKey), label, score: defaultScore, recompute_parent_thread: true }),
    });
    const learnedTag = r?.learned_example_saved ? " • 🎓 nauczono silnik" : "";
    showToast(`✍️ Zmieniono sentyment wiadomości${r.parent_recomputed ? " (przeliczono wątek)" : ""}${learnedTag}`);
  }
  await refreshSentimentAfterOverride(target === "thread" ? idOrKey : (sentimentRowCache.records.get(Number(idOrKey))?.thread_key || ""));
}

async function refreshSentimentAfterOverride(affectedThreadKey = "") {
  // Reload any currently expanded inline turns box for the affected thread
  if (affectedThreadKey) {
    const box = document.querySelector(`[data-sent-turns-box="${CSS.escape(affectedThreadKey)}"]`);
    if (box && !box.classList.contains("hidden")) {
      box.dataset.loaded = "0";
      await reloadExpandedSentimentThread(affectedThreadKey);
    }
  }
  await Promise.all([
    loadSentimentTab({ skipSearchReset: true }),
    runSentimentAsyncSearch({ append: false }),
    window.AlfredWorkspace?.loadSentimentLearning?.(),
  ]);
}

async function reloadExpandedSentimentThread(threadKey) {
  const box = document.querySelector(`[data-sent-turns-box="${CSS.escape(threadKey)}"]`);
  if (!box) return;
  box.innerHTML = '<div class="muted-note">⏳ Ładuję wiadomości wątku z oceną kontekstową vs solo…</div>';
  try {
    const data = await apiJson(`/api/sentiment/thread?thread_key=${encodeURIComponent(threadKey)}`);
    const turns = data.turns || [];
    if (!turns.length) {
      box.innerHTML = '<div class="muted-note">Brak pojedynczych wpisów w tym wątku.</div>';
      box.dataset.loaded = "1";
      return;
    }
    const q = ($("#sent-q")?.value || "").trim();
    box.innerHTML = turns.map((t) => {
      const fullRec = { ...t, thread_key: threadKey, chat_name: data.thread?.chat_name || "", platform: data.thread?.platform || "" };
      sentimentRowCache.records.set(Number(t.sentiment_id), fullRec);
      const spHtml = t.speaker_id
        ? personLinkPillHtml(t.speaker_id, { label: t.speaker_name })
        : `<strong>${esc(t.speaker_name)}</strong>`;
      const scStr = `${Number(t.score) >= 0 ? "+" : ""}${Number(t.score).toFixed(2)}`;
      const rawStr = t.raw_score != null ? `${Number(t.raw_score) >= 0 ? "+" : ""}${Number(t.raw_score).toFixed(2)}` : null;
      const badgeHtml = t.manual_override
        ? `<span class="sent-manual-badge" title="${esc(t.manual_note || "Korekta ręczna")}">✍️ ${scStr}</span>`
        : (t.context_adjusted && rawStr !== null
          ? `<span class="sent-ctx-badge" title="Bez kontekstu wątku pojedyncza wiadomość miała wynik ${rawStr}; kontekst rozmowy skorygował ją do ${scStr}">🎯 kontekst: ${scStr} (solo: ${rawStr})</span>`
          : `<span class="pill ${t.label === "positive" ? "pill-ok" : (t.label === "negative" ? "pill-err" : "pill-muted")}" style="font-size:11px;padding:1px 6px">${scStr}</span>`);
      const qbtns = `<span class="sent-quick-edit" style="margin-top:0">
        <button type="button" class="sent-qbtn ${t.label === "positive" ? "is-active" : ""}" data-sent-quick-record="${t.sentiment_id}" data-lbl="positive" title="Pozytywny">😊</button>
        <button type="button" class="sent-qbtn ${t.label === "neutral" ? "is-active" : ""}" data-sent-quick-record="${t.sentiment_id}" data-lbl="neutral" title="Neutralny">⚖️</button>
        <button type="button" class="sent-qbtn ${t.label === "negative" ? "is-active" : ""}" data-sent-quick-record="${t.sentiment_id}" data-lbl="negative" title="Napięty">⚡</button>
        <button type="button" class="sent-qbtn" data-sent-edit-record="${t.sentiment_id}" title="Edytuj sentyment tej wiadomości">✏️</button>
      </span>`;
      return `<div class="sent-turn-row ${t.context_adjusted || t.manual_override ? "is-adjusted" : ""}">
        <span class="muted-note" style="font-size:11px;white-space:nowrap">${fmtTime(t.occurred_at)}</span>
        ${spHtml}
        ${badgeHtml}
        <span style="flex:1;min-width:180px">${highlightSearchTextHtml(t.excerpt, q)}</span>
        ${qbtns}
      </div>`;
    }).join("");
    box.dataset.loaded = "1";
  } catch (err) {
    box.innerHTML = `<div class="alert alert-err">Błąd ładowania wątku: ${esc(err.message)}</div>`;
  }
}

function renderSentimentNarrative(rep, isAi = false) {
  if (!rep) return;
  const headEl = $("#sent-narrative-headline");
  const bodyEl = $("#sent-narrative-body");
  const atmPill = $("#sent-atm-pill");
  const modPill = $("#sent-model-pill");
  const metaEl = $("#sent-narrative-meta");
  const posUl = $("#sent-highlights-pos");
  const negUl = $("#sent-tension-src");
  const dynEl = $("#sent-dynamics-text");
  const recUl = $("#sent-recommendations");

  if (headEl) headEl.textContent = rep.headline || "Zbiorcza analiza sentymentu";
  if (bodyEl) bodyEl.textContent = rep.narrative || "";
  if (atmPill) {
    atmPill.textContent = `${rep.atmosphere_emoji || "🎭"} ${rep.atmosphere_label || "—"}`;
    const avg = Number(sentimentLastOverview?.summary?.avg_score || 0);
    atmPill.className = `pill ${avg >= 0.15 ? "pill-ok" : (avg <= -0.12 ? "pill-err" : "pill-blue")}`;
  }
  if (modPill) {
    modPill.textContent = isAi ? `🧠 ${rep.model_used || "gemma-4-12b"}` : `⚡ ${rep.model_used || "instant"}`;
    modPill.className = `pill ${isAi ? "pill-purple" : "pill-muted"}`;
  }
  if (metaEl) {
    metaEl.textContent = isAi && rep.created_at
      ? `Wygenerowano lokalnie (${rep.model_used || "LLM"}): ${fmtTime(rep.created_at)} (próba: ${rep.sample_count ?? 0} wpisów, 0 chmury).`
      : `Opis aktualizowany automatycznie dla aktywnych filtrów (próba: ${rep.sample_count ?? 0} wpisów). Kliknij „Raport opisowy AI (lokalnie)” dla pogłębionej syntezy.`;
  }
  const posList = Array.isArray(rep.highlights_positive) ? rep.highlights_positive : [];
  if (posUl) {
    posUl.innerHTML = posList.length
      ? posList.map((x) => `<li>${esc(x)}</li>`).join("")
      : '<li class="muted-note">Brak wyraźnych wyróżników pozytywnych w tym filtrze.</li>';
  }
  const negList = Array.isArray(rep.tension_sources) ? rep.tension_sources : [];
  if (negUl) {
    negUl.innerHTML = negList.length
      ? negList.map((x) => `<li>${esc(x)}</li>`).join("")
      : '<li class="muted-note">✅ Brak wyraźnych źródeł napięć w tym okresie.</li>';
  }
  if (dynEl) dynEl.textContent = rep.dynamics || "";
  const recList = Array.isArray(rep.recommendations) ? rep.recommendations : [];
  if (recUl) {
    recUl.innerHTML = recList.map((x) => `<li>💡 ${esc(x)}</li>`).join("");
  }
}

function renderSentimentTrendSvg(timeline) {
  const wrap = $("#sent-trend-chart");
  const pill = $("#sent-trend-pill");
  if (!wrap) return;
  const pts = Array.isArray(timeline) ? timeline : [];
  if (pill) pill.textContent = `${pts.length} dni z aktywnością`;
  if (!pts.length) {
    wrap.innerHTML = '<div class="muted-note" style="padding:18px 0">Brak punktów dziennych dla wybranego filtra — uruchom Backfill sentymentu lub rozszerz zakres dni.</div>';
    return;
  }

  const W = 820;
  const H = 205;
  const padL = 44;
  const padR = 18;
  const padT = 18;
  const padB = 30;
  const innerW = W - padL - padR;
  const innerH = H - padT - padB;
  const yOf = (val) => padT + ((1 - Math.max(-1, Math.min(1, Number(val || 0)))) / 2) * innerH;
  const xOf = (i) => pts.length === 1 ? padL + innerW / 2 : padL + (i / (pts.length - 1)) * innerW;
  const yZero = yOf(0);

  const coords = pts.map((p, i) => ({ x: xOf(i), y: yOf(p.avg_score), ...p }));
  const linePath = coords.map((c, i) => `${i === 0 ? "M" : "L"}${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(" ");
  const areaPath = coords.length >= 2
    ? `${linePath} L${coords[coords.length - 1].x.toFixed(1)},${yZero.toFixed(1)} L${coords[0].x.toFixed(1)},${yZero.toFixed(1)} Z`
    : "";

  const labelStep = Math.max(1, Math.ceil(coords.length / 8));
  const xLabels = coords
    .filter((_, i) => i === 0 || i === coords.length - 1 || i % labelStep === 0)
    .map((c) => `<text x="${c.x.toFixed(1)}" y="${H - 8}" text-anchor="middle" fill="#94a3b8" font-size="10">${esc(fmtDateOnly(c.day))}</text>`)
    .join("");

  const dots = coords.map((c) => {
    const col = sentScoreColor(c.avg_score);
    const r = Math.min(6.5, 3 + Math.log2(1 + (c.total || 1)));
    const tip = `${fmtDateOnly(c.day)}: średnia ${c.avg_score >= 0 ? "+" : ""}${Number(c.avg_score).toFixed(2)} (${c.total} wpisów • 😊 ${c.pos} / ⚖️ ${c.neu} / ⚡ ${c.neg})`;
    return `<circle cx="${c.x.toFixed(1)}" cy="${c.y.toFixed(1)}" r="${r.toFixed(1)}" fill="${col}" stroke="#0f172a" stroke-width="1.5"><title>${esc(tip)}</title></circle>`;
  }).join("");

  wrap.innerHTML = `<svg class="sent-chart-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet">
    <defs>
      <linearGradient id="sentAreaGrad" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="#22c55e" stop-opacity="0.28"/>
        <stop offset="50%" stop-color="#38bdf8" stop-opacity="0.08"/>
        <stop offset="100%" stop-color="#f43f5e" stop-opacity="0.24"/>
      </linearGradient>
    </defs>
    <line x1="${padL}" y1="${yOf(1)}" x2="${W - padR}" y2="${yOf(1)}" stroke="rgba(148,163,184,0.12)" />
    <line x1="${padL}" y1="${yOf(0.5)}" x2="${W - padR}" y2="${yOf(0.5)}" stroke="rgba(34,197,94,0.14)" stroke-dasharray="3 4" />
    <line x1="${padL}" y1="${yZero}" x2="${W - padR}" y2="${yZero}" stroke="rgba(226,232,240,0.4)" stroke-dasharray="5 4" />
    <line x1="${padL}" y1="${yOf(-0.5)}" x2="${W - padR}" y2="${yOf(-0.5)}" stroke="rgba(244,63,94,0.14)" stroke-dasharray="3 4" />
    <line x1="${padL}" y1="${yOf(-1)}" x2="${W - padR}" y2="${yOf(-1)}" stroke="rgba(148,163,184,0.12)" />
    <text x="${padL - 6}" y="${yOf(1) + 4}" text-anchor="end" fill="#22c55e" font-size="10">+1.0</text>
    <text x="${padL - 6}" y="${yZero + 4}" text-anchor="end" fill="#94a3b8" font-size="10">0.0</text>
    <text x="${padL - 6}" y="${yOf(-1) + 4}" text-anchor="end" fill="#f43f5e" font-size="10">-1.0</text>
    ${areaPath ? `<path d="${areaPath}" fill="url(#sentAreaGrad)" />` : ""}
    ${coords.length >= 2 ? `<path d="${linePath}" fill="none" stroke="#38bdf8" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round" />` : ""}
    ${dots}
    ${xLabels}
  </svg>`;
}

function renderSentimentBackfillState(data) {
  const job = data?.job || data || {};
  const running = !!job.running;
  const btn = $("#btn-sent-backfill");
  if (btn) btn.disabled = running;
  const cancelBtn = $("#btn-sent-backfill-cancel");
  if (cancelBtn) cancelBtn.classList.toggle("hidden", !running);
  const box = $("#sent-bf-status");
  if (!box) return;
  const scopeTag = job.scope_label || job.result?.scope_label || "";
  const scopeBadge = scopeTag ? ` <span class="pill pill-blue">${esc(scopeTag)}</span>` : "";
  if (running) {
    const isPaused = String(job.phase || "").includes("Wstrzymano");
    box.innerHTML = `<div class="alert ${isPaused ? "alert-warn" : "alert-info"}">${isPaused ? "⏸️" : "⏳"} <strong>${esc(job.phase || "Analizuję wątki rozmów i wypowiedzi…")}</strong>${scopeBadge} (czas: ${esc(job.elapsed_s ?? 0)} s)</div>`;
  } else if ((job.status === "cancelled" || job.status === "preempted") && job.result) {
    const r = job.result;
    const icon = job.status === "cancelled" ? "⏹️" : "🛡️";
    box.innerHTML = `<div class="alert alert-warn">${icon} ${esc(job.phase || "Przerwano backfill")}${scopeBadge} (zapisano dotychczas: <strong>${r.threads_scored ?? 0}</strong> wątków / <strong>${r.scored ?? 0}</strong> wpisów, czas: ${esc(job.elapsed_s ?? 0)} s).</div>`;
  } else if (job.status === "done" && job.result) {
    const r = job.result;
    const thPart = r.threads_scored ? `<strong>${r.threads_scored}</strong> wątków rozmów (` : "";
    const adjPart = r.context_adjusted ? `, skorygowano kontekstem: <strong>${r.context_adjusted}</strong>` : "";
    const pausePart = r.preempt_pauses ? `, wstrzymań dla priorytetu: <strong>${r.preempt_pauses}</strong>` : "";
    const endParen = r.threads_scored ? ")" : "";
    const zeroHint = Number(r.scored ?? 0) === 0 && !r.force_recompute
      ? ' <span class="muted-note">— wszystkie wpisy w tym zakresie są już ocenione (zaznacz 🔁 Przelicz ponownie, aby przeliczyć od nowa).</span>'
      : "";
    box.innerHTML = `<div class="alert alert-ok">✅ Zakończono analizę wątków (${esc(job.elapsed_s ?? 0)} s)${scopeBadge}: oceniono ${thPart}<strong>${r.scored ?? 0}</strong> wpisów — dom L1: <strong>${r.l1_scored ?? 0}</strong>, czaty: <strong>${r.messages_scored ?? 0}</strong>${adjPart}${pausePart}${endParen} • silnik: <code>${esc(r.analyzer || "e5+lexicon+thread")}</code>.${zeroHint}</div>`;
  } else if (job.status === "error") {
    box.innerHTML = `<div class="alert alert-err">❌ Błąd backfillu sentymentu: ${esc(job.error || job.phase)}</div>`;
  } else {
    box.innerHTML = "";
  }
}

function renderSentimentModelConfigUI(cfg, models = null, preemption = null) {
  if (!cfg) return;
  const setVal = (sel, v) => {
    const el = $(sel);
    if (el && v !== undefined && v !== null) el.value = String(v);
  };
  setVal("#sent-cfg-policy", cfg.model_policy || "primary_with_fallback");
  setVal("#sent-cfg-primary", cfg.primary_model || "gemma");
  setVal("#sent-cfg-fallback", cfg.fallback_model || "bocian");
  setVal("#sent-cfg-scope", cfg.llm_scope || "summary_only");
  setVal("#sent-cfg-preempt-act", cfg.preempt_action || "yield_and_resume");
  setVal("#sent-cfg-interval", cfg.auto_interval_minutes ?? 15);
  if ($("#sent-cfg-auto-enabled")) $("#sent-cfg-auto-enabled").checked = cfg.auto_enabled !== false;
  if ($("#sent-cfg-preempt-crit")) $("#sent-cfg-preempt-crit").checked = cfg.preempt_on_critical !== false;
  if ($("#sent-cfg-preempt-drm")) $("#sent-cfg-preempt-drm").checked = cfg.preempt_on_dreaming !== false;
  if ($("#sent-cfg-weekly-digest")) $("#sent-cfg-weekly-digest").checked = !!cfg.weekly_digest_enabled;

  const modelShort = { gemma: "Gemma", bocian: "Bocian", "qwen-flash": "Qwen", e5_lexicon: "E5+PL", none: "brak" };
  let chainTxt = "";
  if (cfg.model_policy === "primary_only") chainTxt = `${modelShort[cfg.primary_model] || cfg.primary_model} (tylko podst.)`;
  else if (cfg.model_policy === "fallback_only") chainTxt = `${modelShort[cfg.fallback_model] || cfg.fallback_model} (zapasowy)`;
  else {
    const p = modelShort[cfg.primary_model] || cfg.primary_model;
    const f = modelShort[cfg.fallback_model] || cfg.fallback_model;
    chainTxt = cfg.fallback_model && cfg.fallback_model !== "none" && cfg.fallback_model !== cfg.primary_model ? `${p} → ${f}` : p;
  }
  const pill = $("#sent-model-cfg-pill");
  if (pill) {
    const preOn = preemption && preemption.preempted;
    const shield = (cfg.preempt_on_critical || cfg.preempt_on_dreaming) ? " • 🛡️ priorytet" : "";
    const ivTxt = cfg.auto_enabled === false ? " • auto WYŁ." : ` • ⏱ co ${cfg.auto_interval_minutes ?? 15} min`;
    pill.textContent = preOn
      ? `⏸️ Ustępuje (${preemption.reason === "critical_path" ? "Głos/Czat" : "Dreaming"}) • ${chainTxt}`
      : `🤖 Model: ${chainTxt}${ivTxt}${shield}`;
    pill.className = `pill ${preOn ? "pill-warn" : "pill-purple"}`;
  }
  const stEl = $("#sent-cfg-models-status");
  if (stEl && Array.isArray(models)) {
    const pills = models.map((m) => {
      const cls = m.busy ? "pill-warn" : (m.available ? "pill-ok" : "pill-muted");
      return `<span class="pill ${cls}" title="${esc(m.label)}">${esc(modelShort[m.id] || m.id)}: ${esc(m.status_detail || (m.available ? "OK" : "offline"))}</span>`;
    });
    if (preemption && preemption.preempted) {
      pills.unshift(`<span class="pill pill-warn">⚡ Aktywne ważniejsze zadanie: ${esc(preemption.reason)}</span>`);
    }
    stEl.innerHTML = pills.join(" ");
  }
}

async function loadSentimentModelConfig() {
  try {
    const data = await apiJson("/api/sentiment/config");
    renderSentimentModelConfigUI(data.config, data.models, data.preemption);
  } catch {}
}

async function saveSentimentModelConfig() {
  const btn = $("#btn-sent-cfg-save");
  if (btn) btn.disabled = true;
  try {
    const ivRaw = Math.max(1, Math.min(1440, parseInt($("#sent-cfg-interval")?.value || "15", 10) || 15));
    const autoEn = $("#sent-cfg-auto-enabled") ? !!$("#sent-cfg-auto-enabled").checked : true;
    const payload = {
      model_policy: $("#sent-cfg-policy")?.value || "primary_with_fallback",
      primary_model: $("#sent-cfg-primary")?.value || "gemma",
      fallback_model: $("#sent-cfg-fallback")?.value || "bocian",
      llm_scope: $("#sent-cfg-scope")?.value || "summary_only",
      preempt_action: $("#sent-cfg-preempt-act")?.value || "yield_and_resume",
      preempt_on_critical: !!$("#sent-cfg-preempt-crit")?.checked,
      preempt_on_dreaming: !!$("#sent-cfg-preempt-drm")?.checked,
      weekly_digest_enabled: !!$("#sent-cfg-weekly-digest")?.checked,
      auto_enabled: autoEn,
      auto_interval_minutes: ivRaw,
    };
    const data = await apiJson("/api/sentiment/config", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    renderSentimentModelConfigUI(data.config, data.models, data.preemption);
    const ivNote = data.config?.auto_enabled === false ? "auto WYŁ." : `auto co ${data.config?.auto_interval_minutes ?? ivRaw} min`;
    showToast(`💾 Zapisano konfigurację sentymentu (${(data.effective_chain || []).join(" → ")}, ${ivNote})`);
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function cancelSentimentBackfill() {
  const data = await apiJson("/api/sentiment/backfill/cancel", {
    method: "POST",
    body: JSON.stringify({}),
  });
  renderSentimentBackfillState(data);
  showToast("⏹️ Wysłano sygnał przerwania backfillu sentymentu");
}

function getSentimentBackfillPayload() {
  const category = $("#sent-bf-category")?.value || "all";
  const platform = $("#sent-bf-platform")?.value || "";
  const chatTarget = $("#sent-bf-chat")?.value || "";
  const speaker = $("#sent-bf-speaker")?.value || "";
  const dateFrom = ($("#sent-bf-date-from")?.value || "").trim();
  const dateTo = ($("#sent-bf-date-to")?.value || "").trim();
  const days = (dateFrom || dateTo) ? 0 : Number($("#sent-bf-days")?.value ?? 0);
  const forceRecompute = !!$("#sent-bf-force")?.checked;
  return {
    category,
    platform,
    chat_id: chatTarget,
    speaker,
    days,
    date_from: dateFrom,
    date_to: dateTo,
    force_recompute: forceRecompute,
  };
}

function populateSentimentBackfillTargetDropdown() {
  const chatSel = $("#sent-bf-chat");
  if (!chatSel) return;
  const prev = chatSel.value || "";
  const catF = $("#sent-bf-category")?.value || "all";
  const platF = $("#sent-bf-platform")?.value || "";
  const filtered = (sentimentBackfillTargetsCache || []).filter((t) => {
    if (catF !== "all" && t.category !== catF) return false;
    if (platF && t.platform !== platF) return false;
    return true;
  });
  const totalPending = filtered.reduce((acc, t) => acc + Number(t.pending_count || 0), 0);
  const headLbl = `💬 Wszystkie pasujące czaty / strefy (${filtered.length}${totalPending > 0 ? `, ⏳ ${totalPending} czeka` : ""})`;
  const opts = [`<option value="">${esc(headLbl)}</option>`];
  for (const t of filtered) {
    const icon = t.platform === "voice" ? "🏠" : (t.is_group ? "👥" : "👤");
    const statusTxt = t.pending_count > 0 ? `⏳ ${t.pending_count} czeka / ${t.total_count}` : `${t.total_count} wiad.`;
    opts.push(
      `<option value="${esc(t.target_key)}">${icon} ${esc(t.chat_name)} (${esc(t.platform)} • ${esc(statusTxt)})</option>`
    );
  }
  chatSel.innerHTML = opts.join("");
  if (Array.from(chatSel.options).some((o) => o.value === prev)) {
    chatSel.value = prev;
  } else {
    chatSel.value = "";
  }
  updateSentimentBackfillScopePreview();
}

function updateSentimentBackfillScopePreview() {
  const pill = $("#sent-bf-scope-pill");
  const btn = $("#btn-sent-backfill");
  const resetBtn = $("#btn-sent-bf-reset");
  const p = getSentimentBackfillPayload();

  const matching = (sentimentBackfillTargetsCache || []).filter((t) => {
    if (p.chat_id) return t.target_key === p.chat_id || t.chat_id === p.chat_id || t.channel_key === p.chat_id;
    if (p.category !== "all" && t.category !== p.category) return false;
    if (p.platform && t.platform !== p.platform) return false;
    return true;
  });
  const sumTot = matching.reduce((a, t) => a + Number(t.total_count || 0), 0);
  const sumPend = matching.reduce((a, t) => a + Number(t.pending_count || 0), 0);

  const parts = [];
  let btnSuffix = "";
  if (p.chat_id) {
    const hit = matching[0];
    const lbl = hit ? `${hit.chat_name} (${hit.platform})` : p.chat_id;
    parts.push(`Czat: ${lbl}`);
    btnSuffix = hit ? hit.chat_name : "wybrany czat";
  } else {
    const catLbls = {
      residents_dm: "1:1 domowników",
      home_voice: "Dom (L1)",
      group_chats: "Czaty grupowe",
      other_dm: "Pozostałe 1:1",
    };
    if (p.category !== "all") {
      parts.push(catLbls[p.category] || p.category);
      btnSuffix = catLbls[p.category] || p.category;
    }
    if (p.platform) {
      parts.push(`Kanał: ${p.platform}`);
      if (!btnSuffix) btnSuffix = p.platform;
    }
    if (!parts.length) parts.push(`Wszystkie kanały (${matching.length})`);
  }
  if (p.speaker) {
    const spOpt = $(`#sent-bf-speaker option[value="${CSS.escape(p.speaker)}"]`);
    parts.push(`Osoba: ${spOpt ? spOpt.textContent.replace(/\s*\(\d+\)$/, "") : p.speaker}`);
  }
  if (p.date_from || p.date_to) {
    parts.push(`${p.date_from || "…"} → ${p.date_to || "dziś"}`);
  } else if (p.days > 0) {
    parts.push(`ost. ${p.days} dni`);
  } else {
    parts.push("cała historia");
  }

  const isScoped = Boolean(p.category !== "all" || p.platform || p.chat_id || p.speaker || p.date_from || p.date_to || p.days > 0);
  if (resetBtn) resetBtn.classList.toggle("hidden", !isScoped);

  if (pill) {
    const cntStr = matching.length
      ? (sumPend > 0 ? ` • ⏳ ${sumPend} czeka / ${sumTot}` : ` • ${sumTot} wiad. (0 czeka${p.force_recompute ? " — przeliczę ponownie" : ""})`)
      : " • 0 kanałów";
    pill.textContent = `Zakres: ${parts.join(" • ")}${cntStr}`;
    pill.className = `pill ${sumPend > 0 ? "pill-warn" : (isScoped ? "pill-blue" : "pill-muted")}`;
  }
  if (btn && !btn.disabled) {
    const shortSuf = btnSuffix ? (btnSuffix.length > 26 ? `${btnSuffix.slice(0, 25)}…` : btnSuffix) : "";
    btn.textContent = shortSuf
      ? `📥 Backfill: ${shortSuf}`
      : (isScoped ? "📥 Uruchom Backfill (wybrany zakres)" : "📥 Uruchom Backfill (całość)");
  }
}

function copyActiveFiltersToSentimentBackfill() {
  const params = getSentimentQueryParams();
  if ($("#sent-bf-category")) $("#sent-bf-category").value = params.category || "all";
  if ($("#sent-bf-platform")) $("#sent-bf-platform").value = params.platform || "";
  populateSentimentBackfillTargetDropdown();
  if ($("#sent-bf-chat") && params.chat_id) {
    const hit = (sentimentBackfillTargetsCache || []).find(
      (t) =>
        (t.chat_id === params.chat_id || t.channel_key === params.chat_id || t.target_key === params.chat_id) &&
        (!params.platform || t.platform === params.platform)
    );
    if (hit && Array.from($("#sent-bf-chat").options).some((o) => o.value === hit.target_key)) {
      $("#sent-bf-chat").value = hit.target_key;
    }
  }
  if ($("#sent-bf-speaker") && Array.from($("#sent-bf-speaker").options).some((o) => o.value === (params.speaker || ""))) {
    $("#sent-bf-speaker").value = params.speaker || "";
  }
  if (params.date_from || params.date_to) {
    if ($("#sent-bf-date-from")) $("#sent-bf-date-from").value = params.date_from || "";
    if ($("#sent-bf-date-to")) $("#sent-bf-date-to").value = params.date_to || "";
  } else {
    if ($("#sent-bf-date-from")) $("#sent-bf-date-from").value = "";
    if ($("#sent-bf-date-to")) $("#sent-bf-date-to").value = "";
    const dStr = String(params.days ?? 0);
    if ($("#sent-bf-days") && Array.from($("#sent-bf-days").options).some((o) => o.value === dStr)) {
      $("#sent-bf-days").value = dStr;
    }
  }
  updateSentimentBackfillScopePreview();
  showToast("🎯 Skopiowano aktywne filtry do zakresu backfillu");
}

function resetSentimentBackfillScope() {
  if ($("#sent-bf-category")) $("#sent-bf-category").value = "all";
  if ($("#sent-bf-platform")) $("#sent-bf-platform").value = "";
  if ($("#sent-bf-speaker")) $("#sent-bf-speaker").value = "";
  if ($("#sent-bf-days")) $("#sent-bf-days").value = "0";
  if ($("#sent-bf-date-from")) $("#sent-bf-date-from").value = "";
  if ($("#sent-bf-date-to")) $("#sent-bf-date-to").value = "";
  populateSentimentBackfillTargetDropdown();
  if ($("#sent-bf-chat")) $("#sent-bf-chat").value = "";
  updateSentimentBackfillScopePreview();
}

async function loadSentimentBackfillStatus() {
  if (sentimentPollInFlight) return;
  sentimentPollInFlight = true;
  try {
    const data = await apiJson("/api/sentiment/backfill/status");
    const wasRunning = !!sentimentPollTimer;
    renderSentimentBackfillState(data);
    if (data.job?.running) {
      if (!sentimentPollTimer) {
        sentimentPollTimer = setInterval(() => {
          if (!document.hidden && !sentimentPollInFlight) loadSentimentBackfillStatus();
        }, 2500);
      }
    } else if (wasRunning) {
      clearInterval(sentimentPollTimer);
      sentimentPollTimer = null;
      if (data.job?.status === "done") {
        showToast(`Backfill sentymentu gotowy: oceniono ${data.job.result?.scored ?? 0} wpisów`);
        if (activeTab === "sentiment") await loadSentimentTab();
      } else if (data.job?.status === "error") {
        showToast(`Błąd backfillu sentymentu: ${data.job.error}`, true);
      }
    }
  } catch {
    if (sentimentPollTimer) { clearInterval(sentimentPollTimer); sentimentPollTimer = null; }
  } finally {
    sentimentPollInFlight = false;
  }
}

async function runSentimentBackfill(overridePayload = null) {
  const payload = overridePayload ? { ...overridePayload } : getSentimentBackfillPayload();
  const data = await apiJson("/api/sentiment/backfill", {
    method: "POST",
    body: JSON.stringify(payload),
  });
  renderSentimentBackfillState(data);
  if (data.job?.running && !sentimentPollTimer) {
    sentimentPollTimer = setInterval(() => {
      if (!document.hidden && !sentimentPollInFlight) loadSentimentBackfillStatus();
    }, 2500);
  }
  const scLbl = data.job?.scope_label ? ` (${data.job.scope_label})` : "";
  showToast(`Uruchomiono lokalny backfill sentymentu${scLbl}`);
}

async function runSentimentAiSummary() {
  const btn = $("#btn-sent-ai-summary");
  const prevTxt = btn ? btn.textContent : "";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "⏳ Lokalny LLM pisze raport…";
  }
  try {
    const params = getSentimentQueryParams();
    const res = await apiJson("/api/sentiment/summary", {
      method: "POST",
      body: JSON.stringify(params),
    });
    if (res.report) {
      renderSentimentNarrative(res.report, true);
      showToast(`Wygenerowano raport opisowy (${res.report.model_used || "lokalny LLM"})`);
    }
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = prevTxt || "🧠 Raport opisowy AI (lokalnie)";
    }
  }
}

async function toggleSentimentThreadTurns(btn, threadKey) {
  const box = document.querySelector(`[data-sent-turns-box="${CSS.escape(threadKey)}"]`);
  if (!box) return;
  if (!box.classList.contains("hidden")) {
    box.classList.add("hidden");
    if (btn) btn.textContent = btn.dataset.closedLabel || "▸ Rozwiń wiadomości wątku";
    return;
  }
  box.classList.remove("hidden");
  if (btn) btn.textContent = "▾ Zwiń wiadomości wątku";
  if (box.dataset.loaded === "1") return;
  await reloadExpandedSentimentThread(threadKey);
}

async function loadSentimentTab({ skipSearchReset = false } = {}) {
  if (!personsCache.length) await loadPersonsDirectorySilent();
  if (sentimentOverviewAbort) {
    try { sentimentOverviewAbort.abort(); } catch {}
  }
  sentimentOverviewAbort = new AbortController();
  const params = getSentimentQueryParams();
  updateSentimentActiveFilterChips(params);
  let data;
  try {
    const slimExtra = skipSearchReset
      ? { limit: sentimentSearchState.limit || 40, include_rows: 0, include_meta: 0, include_backfill_targets: 0 }
      : { limit: sentimentSearchState.limit || 40 };
    data = await apiJson(`/api/sentiment/overview?${sentQueryString(params, slimExtra)}`, {
      signal: sentimentOverviewAbort.signal,
    });
  } catch (err) {
    if (err && err.name === "AbortError") return;
    throw err;
  }
  if (skipSearchReset && sentimentLastOverview?.filters_meta && (!data.filters_meta || !Object.keys(data.filters_meta).length)) {
    data.filters_meta = sentimentLastOverview.filters_meta;
  }
  sentimentLastOverview = data;
  if (typeof data.debug_mode === "boolean") setDebugModeUI(data.debug_mode);

  const effectiveView = data.view || "threads";

  // Highlight active category & view segmented buttons
  $$("#sent-cat-pills [data-sent-cat]").forEach((b) => {
    const isAct = (b.getAttribute("data-sent-cat") || "all") === sentimentActiveCat;
    b.classList.toggle("is-active", isAct);
    b.setAttribute("aria-pressed", isAct ? "true" : "false");
  });
  $$("#sent-view-pills [data-sent-view]").forEach((b) => {
    const isAct = (b.getAttribute("data-sent-view") || "threads") === sentimentActiveView;
    b.classList.toggle("is-active", isAct);
    b.setAttribute("aria-pressed", isAct ? "true" : "false");
  });

  // Coverage & Analyzer pills
  const cov = data.coverage || {};
  const covPill = $("#sent-coverage-pill");
  if (covPill) {
    const pend = cov.pending_total ?? 0;
    const thTot = cov.threads_total ?? 0;
    covPill.textContent = `Pokrycie: ${thTot} wątków / ${cov.total_scored ?? 0} z ${cov.total_sources ?? 0} wiad. (${cov.pct_covered ?? 0}%)${pend > 0 ? ` • czeka: ${pend}` : ""}`;
    covPill.className = `pill ${pend > 0 ? "pill-warn" : "pill-ok"}`;
  }
  const anPill = $("#sent-analyzer-pill");
  if (anPill) {
    anPill.textContent = `Silnik: ${String(data.analyzer_mode || "").includes("e5") ? "E5 1024-dim + Kontekst wątku" : "leksykon PL + Kontekst wątku"}`;
  }
  if (data.model_config) {
    renderSentimentModelConfigUI(data.model_config, null, data.preemption || null);
  }

  // Backfill state
  if (data.backfill_job) {
    renderSentimentBackfillState({ job: data.backfill_job });
    if (data.backfill_job.running && !sentimentPollTimer) {
      sentimentPollTimer = setInterval(() => {
        if (!document.hidden && !sentimentPollInFlight) loadSentimentBackfillStatus();
      }, 2500);
    }
  }

  // Populate Chat / Zone and Speaker filter dropdowns cleanly while preserving active values
  const meta = data.filters_meta || {};
  const chatSel = $("#sent-chat");
  if (chatSel) {
    const prevC = chatSel.value || "";
    const activePlats = window.AlfredListKit?.splitMultiFilter ? window.AlfredListKit.splitMultiFilter(params.platform) : (params.platform ? [params.platform] : []);
    const chats = (meta.chats || []).filter((c) => {
      if (sentimentActiveCat !== "all" && c.category !== sentimentActiveCat) return false;
      if (activePlats.length && !activePlats.includes(c.platform)) return false;
      return true;
    });
    const opts = [`<option value="">💬 Wszystkie czaty / strefy (${chats.length})…</option>`];
    for (const c of chats) {
      const icon = c.platform === "voice" ? "🏠" : (c.is_group ? "👥" : "👤");
      opts.push(`<option value="${esc(c.chat_id)}">${icon} ${esc(c.chat_name)} (${esc(c.platform)})</option>`);
    }
    chatSel.innerHTML = opts.join("");
    if (window.AlfredListKit?.restoreSelectValue) {
      window.AlfredListKit.restoreSelectValue(chatSel, prevC, "");
    } else if (Array.from(chatSel.options).some((o) => o.value === prevC)) {
      chatSel.value = prevC;
    }
  }
  const spSel = $("#sent-speaker");
  if (spSel) {
    const prevS = spSel.value || "";
    const sps = meta.speakers || [];
    const opts = [`<option value="">👤 Wszystkie osoby (${sps.length})…</option>`];
    for (const s of sps) {
      const val = s.speaker_id || s.key;
      opts.push(`<option value="${esc(val)}">${esc(s.speaker_name)} (${s.count})</option>`);
    }
    spSel.innerHTML = opts.join("");
    if (window.AlfredListKit?.restoreSelectValue) {
      window.AlfredListKit.restoreSelectValue(spSel, prevS, "");
    } else if (Array.from(spSel.options).some((o) => o.value === prevS)) {
      spSel.value = prevS;
    }
  }

  // Populate scoped Backfill target dropdowns (all source channels: scored + unscored)
  if (Array.isArray(meta.backfill_targets)) {
    sentimentBackfillTargetsCache = meta.backfill_targets;
  }
  const bfSpSel = $("#sent-bf-speaker");
  if (bfSpSel) {
    const prevBs = bfSpSel.value || "";
    const sps = meta.speakers || [];
    const opts = [`<option value="">👤 Wszystkie osoby…</option>`];
    for (const s of sps) {
      const val = s.speaker_id || s.key;
      opts.push(`<option value="${esc(val)}">${esc(s.speaker_name)} (${s.count})</option>`);
    }
    bfSpSel.innerHTML = opts.join("");
    if (Array.from(bfSpSel.options).some((o) => o.value === prevBs)) bfSpSel.value = prevBs;
  }
  populateSentimentBackfillTargetDropdown();

  // Descriptive narrative card
  const aiRep = data.latest_ai_report;
  const instRep = data.descriptive_summary;
  if (aiRep && aiRep.narrative && Math.abs((aiRep.sample_count || 0) - (data.summary?.total || 0)) <= Math.max(5, Math.round((data.summary?.total || 0) * 0.15))) {
    renderSentimentNarrative(aiRep, true);
  } else {
    renderSentimentNarrative(instRep, false);
  }

  // 4 KPI Cards
  const s = data.summary || {};
  const avg = Number(s.avg_score || 0);
  const moodIdx = s.mood_index_0_100 ?? 50;
  const td = s.trend_delta;
  const trendBadge = td != null
    ? `<span class="pill ${td >= 0.04 ? "pill-ok" : (td <= -0.04 ? "pill-err" : "pill-muted")}">${td >= 0 ? "↑ +" : "↓ "}${Number(td).toFixed(2)} vs poprz. okres</span>`
    : '<span class="pill pill-muted">brak poprz. okresu</span>';
  const ctxBadge = (s.context_adjusted_count || 0) > 0
    ? `<span class="pill pill-blue" title="Liczba pojedynczych wiadomości, których wynik lub etykieta zostały skorygowane po uwzględnieniu całego wątku rozmowy">🎯 Korekta kontekstem: ${s.context_adjusted_count} (${s.context_adjusted_pct ?? 0}%)</span>`
    : "";
  const emoChips = (s.top_emotions || []).slice(0, 4)
    .map((e) => `<span class="pill pill-blue">${esc(e.emotion)} (${e.count})</span>`)
    .join(" ") || '<span class="muted-note">—</span>';
  const arcs = s.arc_counts || {};
  const arcMini = [
    arcs.resolution_positive ? `<span class="pill pill-ok" title="Wątki, w których początkowe napięcie zostało rozładowane">📉→📈 Rozładowane: ${arcs.resolution_positive}</span>` : "",
    arcs.escalation ? `<span class="pill pill-err" title="Wątki z eskalacją napięcia">📈→📉 Eskalacje: ${arcs.escalation}</span>` : "",
  ].filter(Boolean).join(" ");
  const catMap = {};
  for (const c of (data.by_category || [])) catMap[c.category] = c;
  // Refresh category pill counts cleanly (invalidate cached sibling counts if time/filters changed)
  const catCountScopeKey = `${params.view}|${params.days}|${params.date_from}|${params.date_to}|${params.platform}|${params.speaker}|${params.label}|${params.arc}|${params.override_filter}|${params.q}`;
  if (sentimentActiveCat === "all") {
    const nextMap = { all: Number(effectiveView === "messages" ? (s.total ?? 0) : (s.threads_total ?? s.total ?? 0)) };
    for (const c of (data.by_category || [])) {
      nextMap[c.category] = Number(c.total ?? 0);
    }
    sentimentCatCountsCache = { key: catCountScopeKey, map: nextMap };
  } else {
    if (sentimentCatCountsCache.key !== catCountScopeKey) {
      sentimentCatCountsCache = { key: catCountScopeKey, map: {} };
    }
    sentimentCatCountsCache.map[sentimentActiveCat] = Number(
      catMap[sentimentActiveCat]?.total ?? (effectiveView === "messages" ? (s.total ?? 0) : (s.threads_total ?? s.total ?? 0))
    );
  }
  $$("#sent-cat-pills [data-sent-cat-cnt]").forEach((cntEl) => {
    const ck = cntEl.getAttribute("data-sent-cat-cnt") || "";
    const v = sentimentCatCountsCache.map[ck];
    if (typeof v === "number" && Number.isFinite(v)) {
      cntEl.textContent = String(v);
      cntEl.classList.remove("hidden");
    } else {
      cntEl.classList.add("hidden");
    }
  });

  const catCompareHtml = [
    ["residents_dm", "💑 1:1 domowników"],
    ["home_voice", "🏠 W domu (L1)"],
    ["group_chats", "👥 Grupy"],
  ].map(([ck, lbl]) => {
    const it = catMap[ck];
    const vTxt = it ? `${it.avg_score >= 0 ? "+" : ""}${Number(it.avg_score).toFixed(2)} (${it.total})` : "brak";
    const col = it ? sentScoreColor(it.avg_score) : "#64748b";
    const isAct = sentimentActiveCat === ck;
    return `<button type="button" class="chip${isAct ? " is-active" : ""}" style="padding:3px 8px;font-size:11.5px" data-sent-jump-cat="${ck}" title="${isAct ? "Aktywny filtr — kliknij ponownie, aby pokazać wszystkie źródła" : "Kliknij, aby przefiltrować do tej kategorii"}">${isAct ? "✓ " : ""}${lbl}: <strong style="color:${col}">${vTxt}</strong></button>`;
  }).join(" ");

  const unitBadge = effectiveView === "threads"
    ? `${s.threads_total ?? s.total ?? 0} wątków / ${s.messages_total ?? 0} wiad.`
    : `${s.total ?? 0} wiad. (${s.threads_total ?? 0} wątków)`;

  const kpiGrid = $("#sent-kpi-grid");
  if (kpiGrid) {
    kpiGrid.innerHTML = `
      <div class="kpi-card">
        <div class="kpi-title">Indeks nastroju ${effectiveView === "threads" ? "wątków" : "wiad."} (0–100)</div>
        <div class="kpi-value" style="color:${sentScoreColor(avg)}">${moodIdx} <span style="font-size:14px;color:var(--text-muted)">(${avg >= 0 ? "+" : ""}${avg.toFixed(2)})</span></div>
        <div class="dbg-pills mt-4">${trendBadge} ${ctxBadge}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-title">Rozkład polaryzacji (${unitBadge})</div>
        <div class="kpi-sub mt-4">😊 ${s.positive_pct ?? 0}% (${s.positive_cnt ?? 0}) • ⚖️ ${s.neutral_pct ?? 0}% (${s.neutral_cnt ?? 0}) • ⚡ ${s.negative_pct ?? 0}% (${s.negative_cnt ?? 0})</div>
        <div class="sent-split-bar" title="Pozytywne / Neutralne / Napięte">
          <div class="sent-split-pos" style="width:${s.positive_pct ?? 0}%"></div>
          <div class="sent-split-neu" style="width:${s.neutral_pct ?? 0}%"></div>
          <div class="sent-split-neg" style="width:${s.negative_pct ?? 0}%"></div>
        </div>
        ${arcMini ? `<div class="dbg-pills mt-4">${arcMini}</div>` : ""}
      </div>
      <div class="kpi-card">
        <div class="kpi-title">Dominujące emocje i tony</div>
        <div class="dbg-pills mt-4">${emoChips}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-title">Porównanie kategorii (${effectiveView === "threads" ? "wg wątków" : "wg wiad."})</div>
        <div class="quick-prompts mt-4">${catCompareHtml}</div>
      </div>`;
  }

  // Daily SVG trend chart
  renderSentimentTrendSvg(data.timeline || []);

  // Refresh active chips & scope summary now that dropdown options and live counts are populated
  updateSentimentActiveFilterChips(getSentimentQueryParams(), s);

  const activeSpeakerSet = new Set(
    window.AlfredListKit?.splitMultiFilter ? window.AlfredListKit.splitMultiFilter(params.speaker) : (params.speaker ? [params.speaker] : [])
  );
  const activeChatSet = new Set(
    window.AlfredListKit?.splitMultiFilter ? window.AlfredListKit.splitMultiFilter(params.chat_id) : (params.chat_id ? [params.chat_id] : [])
  );

  // By Speaker table
  const spTbody = $("#sent-speakers-tbody");
  if (spTbody) {
    const sps = data.by_speaker || [];
    spTbody.innerHTML = sps.map((sp) => {
      const pVal = sp.speaker_id || sp.speaker_key;
      const isSel = activeSpeakerSet.has(String(pVal));
      const pHtml = sp.speaker_id
        ? personLinkPillHtml(sp.speaker_id, { label: sp.speaker_name })
        : `<strong>${esc(sp.speaker_name)}</strong>`;
      const selTag = isSel ? ' <span class="pill pill-blue sent-row-badge">✓ Aktywny filtr</span>' : "";
      const thPart = sp.threads_cnt != null ? `<strong>${sp.threads_cnt}</strong> w. / ` : "";
      return `<tr class="sent-row-clickable${isSel ? " sent-row-active" : ""}" data-sent-pick-speaker="${esc(pVal)}" title="${isSel ? "Aktywny filtr — kliknij ponownie, aby usunąć" : "Kliknij, aby filtrować analizę dla tej osoby"}">
        <td>${pHtml}${selTag}</td>
        <td>${sentMeterHtml(sp.avg_score)}</td>
        <td class="muted-note">${thPart}<strong>${sp.total}</strong> (😊${sp.positive_cnt} / ⚖️${sp.neutral_cnt} / ⚡${sp.negative_cnt})</td>
      </tr>`;
    }).join("") || '<tr><td colspan="3" class="muted-note">Brak danych wg osób</td></tr>';
  }

  // By Chat / Zone table
  const chTbody = $("#sent-chats-tbody");
  if (chTbody) {
    const chs = data.by_chat || [];
    chTbody.innerHTML = chs.map((ch) => {
      const isSel = activeChatSet.has(String(ch.chat_id));
      const thrBtn = ch.platform !== "voice"
        ? ` <button type="button" class="btn btn-secondary btn-xs" data-open-chat-thread="${esc(ch.platform)}" data-chat-id="${esc(ch.chat_id)}" data-chat-name="${esc(ch.chat_name)}" title="Otwórz pełny wątek czatu">💬</button>`
        : "";
      const bfChatBtn = ` <button type="button" class="btn btn-secondary btn-xs" data-sent-bf-chat="${esc(ch.chat_id)}" data-sent-bf-plat="${esc(ch.platform)}" data-sent-bf-name="${esc(ch.chat_name)}" title="Przelicz backfill sentymentu dla tego czatu / strefy (zachowuje korekty ręczne)">🔁</button>`;
      const selTag = isSel ? ' <span class="pill pill-blue sent-row-badge">✓ Aktywny filtr</span>' : "";
      const cntTxt = ch.threads_cnt != null && ch.messages_cnt != null
        ? `<strong>${ch.threads_cnt}</strong> w. / ${ch.messages_cnt} wiad. (😊${ch.positive_cnt} / ⚡${ch.negative_cnt})`
        : `<strong>${ch.total}</strong> (😊${ch.positive_cnt} / ⚡${ch.negative_cnt})`;
      return `<tr class="sent-row-clickable${isSel ? " sent-row-active" : ""}" data-sent-pick-chat="${esc(ch.chat_id)}" title="${isSel ? "Aktywny filtr — kliknij ponownie, aby usunąć" : "Kliknij, aby filtrować analizę dla tego czatu / strefy"}">
        <td><strong>${esc(ch.chat_name)}</strong>${selTag}${thrBtn}${bfChatBtn}<div class="mt-4">${sentCatBadgeHtml(ch.category)} <span class="pill pill-muted">${esc(ch.platform)}</span></div></td>
        <td>${sentMeterHtml(ch.avg_score)}</td>
        <td class="muted-note">${cntTxt}</td>
      </tr>`;
    }).join("") || '<tr><td colspan="3" class="muted-note">Brak danych wg czatów / stref</td></tr>';
  }

  // Drilldown table: rendered via unified search renderer (supports async pagination + manual edits)
  if (!skipSearchReset) {
    const isTh = effectiveView === "threads" && ((data.threads || []).length > 0 || (s.threads_total ?? 0) === 0);
    const rows = isTh ? (data.threads || []) : (data.items || []);
    const totM = isTh ? Number(s.threads_total ?? rows.length) : Number(s.messages_total ?? s.total ?? rows.length);
    renderSentimentSearchResults({
      view: isTh ? "threads" : "messages",
      rows,
      totalMatched: totM,
      hasMore: rows.length < totM,
      append: false,
      query: params.q,
      elapsedMs: null,
    });
    const stEl = $("#sent-search-status");
    if (stEl) {
      stEl.textContent = `⚡ ${totM} ${isTh ? "wątków" : "wiad."}`;
      stEl.className = "pill pill-ok";
    }
  }
}

// ---------------------------------------------------------------------------
// Event Wiring
// ---------------------------------------------------------------------------

document.addEventListener("DOMContentLoaded", () => {
  initSidebarTreeNav();
  initHeaderLinks();
  restoreChatPrefsAndHistory();

  // Boot protected dashboard only after resident PIN auth passes (or when PIN auth is disabled)
  const startAppAfterAuth = () => {
    const rawHashBoot = (window.location.hash || "").replace(/^#/, "").trim();
    const [bootTab, bootSub] = rawHashBoot.split("/");
    const effBootTab = bootTab && TAB_TITLES[bootTab] ? bootTab : "home";
    const metaDelayMs = effBootTab === "chat" ? 120 : 900;
    setTimeout(() => {
      if (window.AlfredAuth && !window.AlfredAuth.isAuthenticated()) return;
      if (!personsCache.length) loadPersonsDirectorySilent();
      if (!biometricsCache) loadBiometricsStatus({ silent: true });
      if (!globalTtsConfig) loadGlobalTtsConfig({ silent: true });
    }, metaDelayMs);

    if (effBootTab !== "home" && effBootTab !== "system") {
      pingHeaderStatus();
    }
    if (!window._alfredHeaderPingTimer) {
      window._alfredHeaderPingTimer = setInterval(() => {
        if (!document.hidden && (!window.AlfredAuth || window.AlfredAuth.isAuthenticated())) {
          pingHeaderStatus({ silent: true, force: true });
        }
      }, 30000);
    }

    if (bootTab && TAB_TITLES[bootTab]) {
      switchTab(bootTab, bootSub || null, { pushHistory: false });
    } else {
      switchTab("home", null, { pushHistory: false });
    }
  };

  if (window.AlfredAuth?.bootstrap) {
    window.AlfredAuth.bootstrap(startAppAfterAuth);
  } else {
    startAppAfterAuth();
  }

  // Lazy-hydrate Debug Inspector <details> only when user actually expands one (avoids 100x JSON.stringify on load)
  $("#chat-messages")?.addEventListener("toggle", (e) => {
    const det = e.target;
    if (!det || det.tagName !== "DETAILS" || !det.open || det.dataset.lazyDebug !== "1") return;
    const row = det.closest(".msg-row.alfred");
    const dbg = row?._alfredRes?.debug_context;
    det.dataset.lazyDebug = "done";
    if (!dbg) return;
    const fullHtml = renderDebugInspector(dbg);
    const tmp = document.createElement("div");
    tmp.innerHTML = fullHtml;
    const fresh = tmp.firstElementChild;
    if (fresh) {
      fresh.open = true;
      det.replaceWith(fresh);
    }
  }, true);

  // Restore persisted Audit Log & Memory Browse filter preferences in sessionStorage
  try {
    const savedLogSvc = sessionStorage.getItem("alfred_log_service");
    if (savedLogSvc && $("#log-service") && Array.from($("#log-service").options).some((o) => o.value === savedLogSvc)) {
      $("#log-service").value = savedLogSvc;
      $$(".log-svc-chip").forEach((ch) => ch.classList.toggle("active", ch.dataset.quickLogSvc === savedLogSvc));
    }
    const savedLogFilter = sessionStorage.getItem("alfred_log_filter");
    if (savedLogFilter && $("#log-filter")) $("#log-filter").value = savedLogFilter;
    const savedLayer = sessionStorage.getItem("alfred_browse_layer");
    if (savedLayer && $("#browse-layer") && Array.from($("#browse-layer").options).some((o) => o.value === savedLayer)) {
      $("#browse-layer").value = savedLayer;
    }
    const savedScope = sessionStorage.getItem("alfred_browse_scope");
    if (savedScope !== null && $("#browse-scope") && Array.from($("#browse-scope").options).some((o) => o.value === savedScope)) {
      $("#browse-scope").value = savedScope;
    }
  } catch {}

  const handleRouteSync = () => {
    if (window.AlfredAuth && !window.AlfredAuth.isAuthenticated()) return;
    const h = (window.location.hash || "").replace(/^#/, "").trim();
    const [ht, hs] = h.split("/");
    if (ht && TAB_TITLES[ht] && (ht !== activeTab || (hs && hs !== activeSubtabs[ht]))) {
      switchTab(ht, hs || null, { pushHistory: false });
    } else if (!ht && activeTab !== "home") {
      switchTab("home", null, { pushHistory: false });
    }
  };
  window.addEventListener("hashchange", handleRouteSync);
  window.addEventListener("popstate", handleRouteSync);

  $("#brand-home-link")?.addEventListener("click", () => switchTab("home"));
  $$(".nav-btn").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));
  $("#btn-refresh").addEventListener("click", () => {
    window.AlfredInvalidateApiCache?.();
    refreshActiveTab();
  });
  $("#btn-ui-update-pill")?.addEventListener("click", () => window.location.reload());
  $("#topbar-breadcrumb")?.addEventListener("click", (e) => {
    const btn = e.target.closest?.("[data-bc-nav]");
    if (btn) switchTab(btn.getAttribute("data-bc-nav"));
  });
  $("#mobile-bottom-nav")?.addEventListener("click", (e) => {
    const btn = e.target.closest?.(".mbn-btn");
    if (!btn) return;
    if (btn.dataset.mbnAction === "menu") {
      const shell = $(".app-shell");
      if (shell?.classList.contains("mobile-sidebar-open")) _closeMobileSidebar();
      else _openMobileSidebar();
      return;
    }
    if (btn.dataset.mbnTab) switchTab(btn.dataset.mbnTab);
  });
  $("#mobile-sidebar-backdrop")?.addEventListener("click", _closeMobileSidebar);
  $("#btn-close-mobile-sidebar")?.addEventListener("click", _closeMobileSidebar);
  $("#jobs-tray")?.addEventListener("toggle", (e) => {
    if (e.target?.open) {
      if (window.AlfredExt?._lastActiveJobs) {
        window.AlfredExt.renderJobsTray(window.AlfredExt._lastActiveJobs, { forceRender: true });
      }
      pollActiveJobsNow({ forceSlots: true });
      syncJobsFastPolling(Math.max(1, Number(window.AlfredExt?._lastActiveJobs?.count || 0)));
    } else {
      syncJobsFastPolling(Number(window.AlfredExt?._lastActiveJobs?.count || 0));
    }
  });

  // Core delegated click handler for all section subtabs (bridges, overview, memory, proactive, config, audit)
  document.addEventListener("click", (e) => {
    const subBtn = e.target?.closest?.("[data-subtab-group] .subtab-btn[data-subtab]");
    if (!subBtn) return;
    const grp = subBtn.closest("[data-subtab-group]")?.dataset?.subtabGroup;
    if (grp) {
      e.preventDefault();
      switchSectionSubtab(grp, subBtn.dataset.subtab);
    }
  });

  // Collapsible Sidebar (desktop) & Off-Canvas Drawer (mobile <= 768px)
  const toggleSidebar = () => {
    const shell = $(".app-shell");
    if (!shell) return;
    if (window.innerWidth <= 768) {
      if (shell.classList.contains("mobile-sidebar-open")) _closeMobileSidebar();
      else _openMobileSidebar();
      return;
    }
    const collapsed = shell.classList.toggle("sidebar-collapsed");
    try { localStorage.setItem("alfred_sidebar_collapsed", collapsed ? "1" : "0"); } catch {}
    setTimeout(() => kgExplorer?.resize(), 180);
  };
  try {
    if (window.innerWidth > 768 && localStorage.getItem("alfred_sidebar_collapsed") === "1") {
      $(".app-shell")?.classList.add("sidebar-collapsed");
    }
  } catch {}
  $("#btn-toggle-sidebar")?.addEventListener("click", toggleSidebar);
  $("#btn-cmd-palette")?.addEventListener("click", openCommandPalette);
  $("#cmd-palette")?.addEventListener("click", (e) => {
    if (e.target === $("#cmd-palette")) closeCommandPalette();
  });
  $("#cmd-input")?.addEventListener("input", _debounce(() => { cmdPaletteIdx = 0; renderCommandPalette(); }, 90));

  // Global ESC key closes topmost modal/drawer (never closes locked PIN auth gate)
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    const authGate = $("#auth-gate-overlay");
    if (authGate && !authGate.classList.contains("hidden")) return;
    if ($(".app-shell")?.classList.contains("mobile-sidebar-open")) {
      _closeMobileSidebar();
      return;
    }
    const openModals = $$(".modal-backdrop:not(.hidden), #person-360-backdrop:not(.hidden)");
    if (!openModals.length) return;
    const top = openModals[openModals.length - 1];
    if (top.id === "person-360-backdrop") {
      window.AlfredWorkspace?.closePerson360?.();
    } else if (top.id === "cmd-palette") {
      closeCommandPalette();
    } else if (top.id === "reclassify-modal") {
      closeReclassifyModal();
    } else if (top.id === "sent-edit-modal") {
      closeSentimentEditModal();
    } else {
      top.classList.add("hidden");
    }
  });
  $("#cmd-input")?.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown") { e.preventDefault(); cmdPaletteIdx = (cmdPaletteIdx + 1) % Math.max(1, cmdPaletteItems.length); renderCommandPalette(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); cmdPaletteIdx = (cmdPaletteIdx - 1 + Math.max(1, cmdPaletteItems.length)) % Math.max(1, cmdPaletteItems.length); renderCommandPalette(); }
    else if (e.key === "Enter" && cmdPaletteItems[cmdPaletteIdx]) {
      e.preventDefault();
      const fn = cmdPaletteItems[cmdPaletteIdx].run;
      closeCommandPalette();
      fn();
    } else if (e.key === "Escape") {
      e.preventDefault();
      closeCommandPalette();
    }
  });
  $("#cmd-results")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-cmd-idx]");
    if (!btn) return;
    const it = cmdPaletteItems[Number(btn.dataset.cmdIdx)];
    closeCommandPalette();
    if (it) it.run();
  });

  // Chat
  $("#chat-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const val = $("#chat-input").value;
    $("#chat-input").value = "";
    sendChatMessage(val);
  });
  $("#btn-chat-clear").addEventListener("click", clearChatHistory);
  $("#btn-chat-export-json")?.addEventListener("click", () => {
    const dd = $("#btn-chat-export-json").closest("details.archive-dd");
    if (dd) dd.open = false;
    exportChatHistoryJson();
  });
  $("#btn-chat-export-md")?.addEventListener("click", () => {
    const dd = $("#btn-chat-export-md").closest("details.archive-dd");
    if (dd) dd.open = false;
    exportChatHistoryMarkdown();
  });
  $("#btn-chat-copy-json")?.addEventListener("click", () => {
    const dd = $("#btn-chat-copy-json").closest("details.archive-dd");
    if (dd) dd.open = false;
    copyChatHistoryJson();
  });
  $("#btn-chat-continuous")?.addEventListener("click", () => {
    if (homeListener.active) homeListener.stop();
    else homeListener.start();
  });
  $("#btn-cont-stop")?.addEventListener("click", () => homeListener.stop());
  $("#btn-cont-manual-wake")?.addEventListener("click", () => {
    if (!homeListener.active) return;
    if (currentChatAbort) { try { currentChatAbort.abort(); } catch {} }
    audioQueue.stop();
    homeListener.armWindow(8000, true);
  });
  $("#continuous-topbar-pill")?.addEventListener("click", () => switchTab("chat"));
  $("#btn-chat-mic").addEventListener("click", () => toggleMicRecording(false));
  $("#btn-chat-stop-audio").addEventListener("click", () => {
    if (currentChatAbort) { try { currentChatAbort.abort(); } catch {} }
    audioQueue.stop();
  });
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      if ($("#cmd-palette")?.classList.contains("hidden")) openCommandPalette();
      else closeCommandPalette();
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "b") {
      e.preventDefault();
      toggleSidebar();
      return;
    }
    if (e.key === "Escape") {
      if (micRecorder && micRecorder.state === "recording") { e.preventDefault(); toggleMicRecording(true); return; }
      if (audioQueue.playing || currentChatAbort) {
        e.preventDefault();
        if (currentChatAbort) { try { currentChatAbort.abort(); } catch {} }
        audioQueue.stop();
        return;
      }
      if (homeListener.active && homeListener.isArmed()) {
        e.preventDefault();
        homeListener.disarmWindow();
        return;
      }
      if (!$("#person-360-backdrop")?.classList.contains("hidden")) { window.AlfredWorkspace?.closePerson360?.(); return; }
      if (!$("#cmd-palette")?.classList.contains("hidden")) { closeCommandPalette(); return; }
      if (!$("#pair-modal")?.classList.contains("hidden")) { closePairModal(); return; }
      if (!$("#media-lightbox-modal")?.classList.contains("hidden")) { closeMediaLightbox(); return; }
      if (!$("#person-modal")?.classList.contains("hidden")) { closePersonModal(); return; }
      if (!$("#person-merge-modal")?.classList.contains("hidden")) { closePersonMergeModal(); return; }
      if (!$("#voiceprint-modal")?.classList.contains("hidden")) { closeVoiceprintModal(); return; }
      if (!$("#quick-link-person-modal")?.classList.contains("hidden")) { closeQuickLinkModal(); return; }
      if (!$("#edit-item-modal")?.classList.contains("hidden")) { closeEditItemModal(); return; }
      if (!$("#lineage-modal")?.classList.contains("hidden")) { closeLineageModal(); return; }
      if (!$("#ignore-chat-modal")?.classList.contains("hidden")) { closeIgnoreChatModal(); return; }
      if (!$("#reclassify-modal")?.classList.contains("hidden")) { closeReclassifyModal(); return; }
      if (!$("#manual-l3-modal")?.classList.contains("hidden")) { $("#manual-l3-modal").classList.add("hidden"); return; }
      if (!$("#timeline-modal")?.classList.contains("hidden")) { $("#timeline-modal").classList.add("hidden"); return; }
      if (!$("#chat-thread-modal")?.classList.contains("hidden")) { $("#chat-thread-modal").classList.add("hidden"); return; }
      if (!$("#sent-edit-modal")?.classList.contains("hidden")) { closeSentimentEditModal(); return; }
      if (activeTab === "chat" && document.activeElement === $("#chat-input")) { $("#chat-input").blur(); return; }
      if (activeTab === "memory" && activeSubtabs.memory === "kg" && kgExplorer) { kgExplorer.clearPath(true); kgExplorer.selectNodeById(null, true); }
      return;
    }
    const tag = (e.target && e.target.tagName) ? e.target.tagName.toLowerCase() : "";
    // Spacebar starts/stops voice note ("Mów") on the Chat tab when not typing or in a modal
    if (activeTab === "chat" && (e.code === "Space" || e.key === " ") && !e.ctrlKey && !e.metaKey && !e.altKey) {
      const anyModalOpen = !!document.querySelector(".modal-backdrop:not(.hidden), .drawer-backdrop:not(.hidden)");
      const isTypingField = ["input", "textarea", "select"].includes(tag) || !!e.target?.isContentEditable;
      const isOtherInteractive = ["button", "a", "summary"].includes(tag) && e.target?.id !== "btn-chat-mic";
      if (!anyModalOpen && !isTypingField && !isOtherInteractive) {
        e.preventDefault();
        if (!e.repeat) toggleMicRecording(false);
        return;
      }
    }
    // Single-key KG canvas shortcuts when not typing in inputs
    if (activeTab === "memory" && activeSubtabs.memory === "kg" && kgExplorer && !["input", "textarea", "select"].includes(tag) && !e.ctrlKey && !e.metaKey && !e.altKey) {
      if (e.key === "+" || e.key === "=") { e.preventDefault(); kgExplorer.zoomByCenter(1.25); }
      else if (e.key === "-") { e.preventDefault(); kgExplorer.zoomByCenter(0.8); }
      else if (e.key === "0" || e.key.toLowerCase() === "f") { e.preventDefault(); kgExplorer.fitToView(true); }
      else if (e.key === " ") { e.preventDefault(); $("#btn-kg-physics")?.click(); }
    }
  });
  ["#chat-speaker", "#chat-zone", "#chat-house-mode", "#chat-channel", "#chat-mode", "#chat-children", "#chat-remote", "#chat-private", "#chat-save-memory", "#chat-voice-reply", "#chat-voice-autosend", "#chat-voice-fillers", "#chat-vad-sensitivity", "#chat-continuous-followup", "#chat-continuous-bargein", "#chat-continuous-transcript"].forEach((s) =>
    $(s)?.addEventListener("change", saveChatPrefs)
  );
  $("#chat-continuous-transcript")?.addEventListener("change", () => {
    if (!$("#chat-continuous-transcript").checked) homeListener._clearLivePending();
  });
  $("#chat-messages")?.addEventListener("change", async (e) => {
    const sel = e.target.closest?.("[data-tr-assign]");
    if (!sel) return;
    const pid = sel.value;
    if (!pid) return;
    const row = sel.closest(".msg-row.transcript");
    const clusterId = row?.dataset.trClusterId || "";
    const clipId = row?.dataset.trClipId || "";
    const l1Id = row?.dataset.trL1Id ? Number(row.dataset.trL1Id) : null;
    const trTs = row?.dataset.trTs ? Number(row.dataset.trTs) : null;
    sel.disabled = true;
    try {
      let displayName = findPersonInCache(pid)?.display_name || pid;
      if (clusterId && isUnknownClusterId(clusterId)) {
        const r = await apiJson("/api/audio/biometrics/clusters/promote", {
          method: "POST",
          body: JSON.stringify({
            cluster_id: clusterId,
            person_id: pid,
            add_voice_samples: true,
            retroactive: true,
          }),
        });
        displayName = r.display_name || displayName;
        biometricsCache = r.biometrics || biometricsCache;
        bioInboxCache = r.inbox || bioInboxCache;
        syncPersonSelectorsAcrossUI();
        renderBiometricsCard();
        updateChatContextSummary();
        applyRetroactiveClusterRenameInChat(clusterId, pid, displayName);
        const rt = r.retroactive || {};
        const retroParts = [
          r.wav_samples_transferred ? `${r.wav_samples_transferred} próbek WAV` : "",
          rt.l1_updated ? `L1: ${rt.l1_updated}` : "",
          rt.l2_updated ? `L2: ${rt.l2_updated}` : "",
          rt.l3_updated ? `L3: ${rt.l3_updated}` : "",
        ].filter(Boolean).join(", ");
        showToast(`✅ Przypisano wstecz ${formatClusterLabel(clusterId)} → ${displayName}${retroParts ? ` (${retroParts})` : ""}`);
        return;
      }
      if (clipId) {
        const r = await apiJson("/api/audio/biometrics/inbox/assign", {
          method: "POST",
          body: JSON.stringify({ clip_id: clipId, person_id: pid, enroll_sample: true, update_l1: true }),
        });
        displayName = r.display_name || displayName;
        biometricsCache = r.biometrics || biometricsCache;
        syncPersonSelectorsAcrossUI();
        updateChatContextSummary();
      } else if (l1Id != null) {
        await apiJson("/api/audio/biometrics/l1/reassign", {
          method: "POST",
          body: JSON.stringify({ utterance_ids: [l1Id], person_id: pid }),
        });
      }
      if (row) {
        row.style.setProperty("--tr-accent", speakerAccentColor(pid));
        const nameEl = row.querySelector(".tr-speaker-name");
        if (nameEl) nameEl.textContent = displayName;
        const bioEl = row.querySelector(".tr-bio-score");
        if (bioEl) bioEl.textContent = "🧬 przypisano";
      }
      if (trTs) {
        const hist = loadChatHistory();
        const hit = hist.find((h) => h.role === "transcript" && h.ts === trTs);
        if (hit) {
          hit.speaker = pid;
          hit.speaker_name = displayName;
          hit.bio_confident = true;
          saveChatHistory(hist);
        }
      }
      sel.value = "";
      showToast(`🧬 Przypisano wypowiedź → ${displayName}${clipId ? " (+dodano próbkę głosu)" : ""}`);
    } catch (err) {
      showToast(`Błąd przypisania mówcy: ${err.message}`, true);
    } finally {
      sel.disabled = false;
    }
  });
  $("#chat-global-tts-pill")?.addEventListener("click", () => {
    switchTab("system", "models");
  });
  $("#chat-vault-live-pill")?.addEventListener("click", () => {
    if ($("#chat-speaker")?.value === "auto") {
      switchTab("persons", "voiceprints");
    }
  });
  $("#btn-persons-goto-biometrics")?.addEventListener("click", () => switchTab("persons", "voiceprints"));
  $("#btn-bio-goto-persons")?.addEventListener("click", () => switchTab("persons", "directory"));
  $("#btn-bio-goto-cleanup")?.addEventListener("click", () => {
    switchTab("system", "cleanup");
    switchCleanupSubtab("selective");
  });
  $$("#bio-subtabs .subtab-btn").forEach((b) =>
    b.addEventListener("click", () => switchBioSubtab(b.dataset.bioSubtab))
  );
  $("#btn-bio-quick-enroll")?.addEventListener("click", () => {
    const pid = $("#bio-quick-person")?.value;
    if (!pid) return;
    const p = findPersonInCache(pid);
    openVoiceprintModal(pid, p?.display_name || pid);
  });
  $("#bio-verify-file")?.addEventListener("change", async (e) => {
    const f = e.target.files?.[0];
    e.target.value = "";
    if (f) await runBiometricsVerifyFile(f);
  });
  const _wireSearch = (cfg) =>
    window.AlfredListKit?.wireExplicitSearchBar ? window.AlfredListKit.wireExplicitSearchBar(cfg) : { clearDirty: () => {} };

  _wireSearch({
    controls: ["#bio-samples-person-filter", "#bio-samples-search"],
    button: "#btn-bio-samples-search",
    target: "#bio-samples-tbody",
    label: "⏳ Filtrowanie próbek…",
    onSearch: renderBiometricsSamplesTable,
  });
  $("#bio-inbox-show-recognized")?.addEventListener("change", () => loadBiometricsInbox());
  $("#bio-inbox-show-assigned")?.addEventListener("change", () => loadBiometricsInbox());
  $("#btn-bio-inbox-refresh")?.addEventListener("click", () => loadBiometricsInbox());
  $("#btn-bio-inbox-clear")?.addEventListener("click", async () => {
    if (!confirm("Wyczyścić całą lokalną kolejkę nagrań post factum?")) return;
    try {
      const r = await apiJson("/api/audio/biometrics/inbox/delete", { method: "POST", body: JSON.stringify({ all: true }) });
      bioInboxCache = r.inbox || [];
      renderBiometricsInbox();
      await loadBiometricsStatus({ silent: true });
      showToast(`🗑️ Wyczyszczono kolejkę post factum (${r.deleted} klipów)`);
    } catch (err) {
      showToast(err.message, true);
    }
  });
  $("#btn-bio-clusters-refresh")?.addEventListener("click", () => loadBiometricsTab().catch((e) => showToast(e.message, true)));
  $("#btn-bio-clusters-clear")?.addEventListener("click", async () => {
    if (!confirm("Usunąć wszystkie klastry nieznanych mówców (Osoba#) oraz ich pasywne próbki WAV?")) return;
    try {
      const r = await apiJson("/api/audio/biometrics/clusters/delete", { method: "POST", body: JSON.stringify({ all: true }) });
      biometricsCache = r.biometrics || biometricsCache;
      renderBiometricsCard();
      renderBiometricsHub();
      showToast(`🗑️ Usunięto wszystkie klastry nieznanych mówców (${r.deleted} klastrów, ${r.wav_samples_deleted} WAV)`);
    } catch (err) {
      showToast(err.message, true);
    }
  });
  $("#bio-clusters-list")?.addEventListener("change", (e) => {
    const sel = e.target.closest?.("[data-bio-cl-person-sel]");
    if (!sel) return;
    const cid = sel.dataset.bioClPersonSel;
    const box = document.querySelector(`[data-bio-cl-new-box="${CSS.escape(cid)}"]`);
    if (box) box.classList.toggle("hidden", sel.value !== "__new__");
  });
  _wireSearch({
    controls: ["#bio-l1-speaker-filter", "#bio-l1-date-from", "#bio-l1-date-to", "#bio-l1-search"],
    button: "#btn-bio-l1-refresh",
    target: "#bio-l1-tbody",
    label: "⏳ Wyszukiwanie wypowiedzi L1…",
    onSearch: () => loadBiometricsL1Attribution().catch((e) => showToast(e.message, true)),
  });
  $("#bio-l1-chk-all")?.addEventListener("change", (e) => {
    $$(".bio-l1-chk").forEach((cb) => { cb.checked = e.target.checked; });
    updateBioL1BatchButton();
  });
  $("#bio-l1-tbody")?.addEventListener("change", (e) => {
    if (e.target.classList?.contains("bio-l1-chk")) updateBioL1BatchButton();
  });
  $("#btn-bio-l1-batch-assign")?.addEventListener("click", async () => {
    const ids = $$(".bio-l1-chk:checked").map((cb) => Number(cb.value));
    const pid = $("#bio-l1-target-person")?.value;
    if (!ids.length || !pid) return;
    try {
      const r = await apiJson("/api/audio/biometrics/l1/reassign", {
        method: "POST",
        body: JSON.stringify({ utterance_ids: ids, person_id: pid }),
      });
      showToast(`✅ Zmieniono mówcę w ${r.updated} wypowiedziach L1 → ${pid} (L2 do rekompresji: ${r.l2_marked_recompress})`);
      await loadBiometricsL1Attribution();
    } catch (err) {
      showToast(err.message, true);
    }
  });
  $("#btn-bio-l1-batch-del")?.addEventListener("click", async () => {
    const ids = $$(".bio-l1-chk:checked").map((cb) => Number(cb.value)).filter((n) => Number.isFinite(n) && n > 0);
    if (!ids.length) return;
    if (!confirm(`Trwale usunąć ${ids.length} zaznaczonych wypowiedzi L1 z bazy danych?`)) return;
    try {
      const r = await apiJson("/api/debug/memory/item/delete", {
        method: "POST",
        body: JSON.stringify({ layer: "l1", ids }),
      });
      showToast(`🗑️ Usunięto ${r.deleted ?? ids.length} wypowiedzi L1`);
      await loadBiometricsL1Attribution();
    } catch (err) {
      showToast(err.message, true);
    }
  });
  $("#tab-persons")?.addEventListener("click", async (e) => {
    const t = e.target.closest("button");
    if (!t) return;
    try {
      if (t.dataset.bioDelProf) {
        const pid = t.dataset.bioDelProf;
        const nm = t.dataset.bioDelName || pid;
        if (!confirm(`Usunąć wzorzec głosu i wszystkie próbki WAV dla „${nm}”?`)) return;
        const r = await apiJson("/api/audio/biometrics/delete", { method: "POST", body: JSON.stringify({ person_id: pid }) });
        biometricsCache = r.biometrics || biometricsCache;
        syncPersonSelectorsAcrossUI();
        renderBiometricsCard();
        renderBiometricsHub();
        showToast(`🗑️ Usunięto wzorzec głosu: ${nm}`);
      } else if (t.dataset.bioMoveProfBtn) {
        const src = t.dataset.bioMoveProfBtn;
        const sel = document.querySelector(`[data-bio-move-prof-sel="${CSS.escape(src)}"]`);
        const dst = sel?.value;
        if (!dst) { showToast("Wybierz docelową osobę z listy", true); return; }
        if (!confirm(`Przenieść / scalić cały wzorzec i próbki WAV z „${src}” do „${dst}”?`)) return;
        const r = await apiJson("/api/audio/biometrics/profile/reassign", {
          method: "POST",
          body: JSON.stringify({ from_person_id: src, to_person_id: dst }),
        });
        biometricsCache = r.biometrics || biometricsCache;
        syncPersonSelectorsAcrossUI();
        renderBiometricsCard();
        renderBiometricsHub();
        showToast(`🔀 Przeniesiono wzorzec ${src} → ${dst} (${r.moved_samples} próbek WAV)`);
      } else if (t.dataset.bioLblSavePid) {
        const pid = t.dataset.bioLblSavePid;
        const sid = t.dataset.bioLblSaveSid;
        const inp = document.querySelector(`[data-bio-lbl-input="${CSS.escape(pid + ":" + sid)}"]`);
        const r = await apiJson("/api/audio/biometrics/sample/update", {
          method: "POST",
          body: JSON.stringify({ person_id: pid, sample_id: sid, label: inp?.value || "" }),
        });
        biometricsCache = r.biometrics || biometricsCache;
        renderBiometricsHub();
        showToast("💾 Zapisano etykietę próbki głosu");
      } else if (t.dataset.bioMoveSamplePid) {
        const src = t.dataset.bioMoveSamplePid;
        const sid = t.dataset.bioMoveSampleSid;
        const sel = document.querySelector(`[data-bio-move-sample-sel="${CSS.escape(src + ":" + sid)}"]`);
        const dst = sel?.value;
        if (!dst) { showToast("Wybierz docelową osobę", true); return; }
        const r = await apiJson("/api/audio/biometrics/sample/reassign", {
          method: "POST",
          body: JSON.stringify({ from_person_id: src, sample_id: sid, to_person_id: dst }),
        });
        biometricsCache = r.biometrics || biometricsCache;
        syncPersonSelectorsAcrossUI();
        renderBiometricsCard();
        renderBiometricsHub();
        showToast(`🔀 Przeniesiono próbkę WAV z ${src} → ${dst} i przeliczono oba wzorce`);
      } else if (t.dataset.bioDelSamplePid) {
        const pid = t.dataset.bioDelSamplePid;
        const sid = t.dataset.bioDelSampleSid;
        if (!confirm("Usunąć tę próbkę WAV i przeliczyć wzorzec głosu z pozostałych?")) return;
        const r = await apiJson("/api/audio/biometrics/sample/delete", {
          method: "POST",
          body: JSON.stringify({ person_id: pid, sample_id: sid }),
        });
        biometricsCache = r.biometrics || biometricsCache;
        syncPersonSelectorsAcrossUI();
        renderBiometricsCard();
        renderBiometricsHub();
        showToast("🗑️ Usunięto próbkę WAV i przeliczono wzorzec");
      } else if (t.dataset.bioInboxAssign) {
        const cid = t.dataset.bioInboxAssign;
        const sel = document.querySelector(`[data-bio-inbox-person="${CSS.escape(cid)}"]`);
        const pid = sel?.value;
        if (!pid) { showToast("Wybierz kontakt z Katalogu osób", true); return; }
        const doEnroll = !!document.querySelector(`[data-bio-inbox-enroll="${CSS.escape(cid)}"]`)?.checked;
        const l1Chk = document.querySelector(`[data-bio-inbox-l1="${CSS.escape(cid)}"]`);
        const doL1 = l1Chk ? !!l1Chk.checked : true;
        const r = await apiJson("/api/audio/biometrics/inbox/assign", {
          method: "POST",
          body: JSON.stringify({ clip_id: cid, person_id: pid, enroll_sample: doEnroll, update_l1: doL1 }),
        });
        biometricsCache = r.biometrics || biometricsCache;
        syncPersonSelectorsAcrossUI();
        renderBiometricsCard();
        renderBiometricsHub();
        await loadBiometricsInbox({ silent: true });
        showToast(`✅ Przypisano klip post factum → ${r.display_name}${doEnroll ? " (+nowa próbka głosu)" : ""}`);
      } else if (t.dataset.bioInboxDel) {
        const cid = t.dataset.bioInboxDel;
        const r = await apiJson("/api/audio/biometrics/inbox/delete", {
          method: "POST",
          body: JSON.stringify({ clip_id: cid }),
        });
        bioInboxCache = r.inbox || [];
        renderBiometricsInbox();
        await loadBiometricsStatus({ silent: true });
        showToast("🗑️ Usunięto klip z kolejki");
      } else if (t.dataset.bioClPromote) {
        const cid = t.dataset.bioClPromote;
        const sel = document.querySelector(`[data-bio-cl-person-sel="${CSS.escape(cid)}"]`);
        const chosen = sel?.value || "";
        if (!chosen) { showToast("Wybierz osobę z Katalogu lub utwórz nową", true); return; }
        let createPerson = null;
        if (chosen === "__new__") {
          const newName = (document.querySelector(`[data-bio-cl-new-name="${CSS.escape(cid)}"]`)?.value || "").trim();
          const newRel = (document.querySelector(`[data-bio-cl-new-rel="${CSS.escape(cid)}"]`)?.value || "znajomy").trim();
          if (!newName) { showToast("Podaj imię / nazwę nowej osoby", true); return; }
          createPerson = { display_name: newName, relation: newRel || "znajomy", voice_access: "none" };
        }
        const addWavs = !!document.querySelector(`[data-bio-cl-add-wavs="${CSS.escape(cid)}"]`)?.checked;
        const retro = !!document.querySelector(`[data-bio-cl-retro="${CSS.escape(cid)}"]`)?.checked;
        t.disabled = true;
        try {
          const r = await apiJson("/api/audio/biometrics/clusters/promote", {
            method: "POST",
            body: JSON.stringify({
              cluster_id: cid,
              person_id: chosen === "__new__" ? "" : chosen,
              create_person: createPerson,
              add_voice_samples: addWavs,
              retroactive: retro,
            }),
          });
          biometricsCache = r.biometrics || biometricsCache;
          if (r.person_created) {
            await loadPersonsDirectorySilent();
          }
          syncPersonSelectorsAcrossUI();
          renderBiometricsCard();
          renderBiometricsHub();
          await loadBiometricsInbox({ silent: true });
          applyRetroactiveClusterRenameInChat(cid, r.person_id, r.display_name);
          const rt = r.retroactive || {};
          showToast(
            `✅ Przypisano wstecz ${r.cluster_display_name} → ${r.display_name} ` +
            `(WAV: ${r.wav_samples_transferred}, L1: ${rt.l1_updated || 0}, L2: ${rt.l2_updated || 0}, L3: ${rt.l3_updated || 0}, KG: ${(rt.kg_entities_updated || 0) + (rt.kg_relations_updated || 0)})`
          );
        } finally {
          t.disabled = false;
        }
      } else if (t.dataset.bioClMergeBtn) {
        const src = t.dataset.bioClMergeBtn;
        const sel = document.querySelector(`[data-bio-cl-merge-sel="${CSS.escape(src)}"]`);
        const dst = sel?.value || "";
        if (!dst) { showToast("Wybierz docelowy klaster Osoba#", true); return; }
        if (!confirm(`Scalić ${formatClusterLabel(src)} do ${formatClusterLabel(dst)} (próbki głosu + historia L1/L2/L3)?`)) return;
        const r = await apiJson("/api/audio/biometrics/clusters/merge", {
          method: "POST",
          body: JSON.stringify({ source_cluster_id: src, target_cluster_id: dst, retroactive: true }),
        });
        biometricsCache = r.biometrics || biometricsCache;
        renderBiometricsCard();
        renderBiometricsHub();
        applyRetroactiveClusterRenameInChat(src, dst, r.target_display_name || formatClusterLabel(dst));
        showToast(`🔀 Scalono ${formatClusterLabel(src)} → ${r.target_display_name} (WAV: +${r.moved_wavs})`);
      } else if (t.dataset.bioClDel) {
        const cid = t.dataset.bioClDel;
        const nm = t.dataset.bioClName || formatClusterLabel(cid);
        if (!confirm(`Usunąć wykrytego mówcę „${nm}” (${cid}) i jego pasywne próbki WAV?`)) return;
        const r = await apiJson("/api/audio/biometrics/clusters/delete", {
          method: "POST",
          body: JSON.stringify({ cluster_id: cid }),
        });
        biometricsCache = r.biometrics || biometricsCache;
        renderBiometricsCard();
        renderBiometricsHub();
        showToast(`🗑️ Usunięto klaster ${nm}`);
      } else if (t.dataset.bioL1RowBtn) {
        const uid = Number(t.dataset.bioL1RowBtn);
        const sel = document.querySelector(`[data-bio-l1-row-sel="${uid}"]`);
        const pid = sel?.value;
        if (!pid) { showToast("Wybierz osobę z listy", true); return; }
        await apiJson("/api/audio/biometrics/l1/reassign", {
          method: "POST",
          body: JSON.stringify({ utterance_ids: [uid], person_id: pid }),
        });
        showToast(`✅ Przypisano L1 #${uid} → ${pid}`);
        await loadBiometricsL1Attribution();
      }
    } catch (err) {
      showToast(err.message || "Błąd operacji biometrii", true);
    }
  });
  $("#btn-bio-verify")?.addEventListener("click", () => runBiometricsVerifyTest());
  $("#btn-bio-rebuild")?.addEventListener("click", async () => {
    try {
      const r = await apiJson("/api/audio/biometrics/rebuild", { method: "POST", body: "{}" });
      biometricsCache = r.biometrics || biometricsCache;
      syncPersonSelectorsAcrossUI();
      renderBiometricsCard();
      renderPersonsTable();
      if (activeTab === "persons") renderBiometricsHub();
      showToast(`🔄 Przeliczono wektory głosu (${r.total_persons} osób, ${r.total_samples} próbek WAV)`);
    } catch (err) {
      showToast(err.message, true);
    }
  });
  $("#btn-bio-refresh")?.addEventListener("click", () => loadBiometricsStatus());
  $("#vp-upload-file")?.addEventListener("change", async (e) => {
    const f = e.target.files?.[0];
    e.target.value = "";
    if (f) await uploadVoiceprintFile(f);
  });
  $("#cont-ambient-list")?.addEventListener("change", async (e) => {
    const sel = e.target.closest("[data-cont-enroll-idx]");
    if (!sel) return;
    const pid = sel.value;
    if (!pid) return;
    const idx = Number(sel.getAttribute("data-cont-enroll-idx"));
    const item = homeListener.ambientLog[idx];
    sel.value = "";
    if (!item || !item.wavB64) return;
    try {
      const res = await apiJson("/api/audio/biometrics/enroll", {
        method: "POST",
        body: JSON.stringify({
          person_id: pid,
          audio_b64: item.wavB64,
          source: "continuous",
          label: item.rawText || item.text || "",
        }),
      });
      biometricsCache = res.biometrics || biometricsCache;
      syncPersonSelectorsAcrossUI();
      updateChatContextSummary();
      showToast(`🧬 Zapisano nagranie z nasłuchu jako próbkę #${res.samples_count} dla ${res.display_name}!`);
    } catch (err) {
      showToast(`Błąd zapisu próbki: ${err.message}`, true);
    }
  });
  $("#bio-thresh-range")?.addEventListener("input", (e) => {
    if ($("#bio-thresh-val")) $("#bio-thresh-val").textContent = Number(e.target.value).toFixed(2);
  });
  $("#bio-margin-range")?.addEventListener("input", (e) => {
    if ($("#bio-margin-val")) $("#bio-margin-val").textContent = Number(e.target.value).toFixed(2);
  });
  $("#bio-cluster-thresh-range")?.addEventListener("input", (e) => {
    if ($("#bio-cluster-thresh-val")) $("#bio-cluster-thresh-val").textContent = Number(e.target.value).toFixed(2);
  });
  $("#btn-bio-save-cfg")?.addEventListener("click", async () => {
    try {
      const th = Number($("#bio-thresh-range")?.value || 0.58);
      const mg = Number($("#bio-margin-range")?.value || 0.06);
      const cth = Number($("#bio-cluster-thresh-range")?.value || 0.48);
      const r = await apiJson("/api/audio/biometrics/config", {
        method: "POST",
        body: JSON.stringify({ threshold: th, min_margin: mg, cluster_threshold: cth }),
      });
      biometricsCache = r.biometrics || biometricsCache;
      renderBiometricsCard();
      updateChatContextSummary();
      showToast(`💾 Zapisano progi biometrii (próg ${th.toFixed(2)}, margin ${mg.toFixed(2)}, Osoba# ${cth.toFixed(2)})`);
    } catch (err) {
      showToast(err.message, true);
    }
  });
  $("#btn-vp-close")?.addEventListener("click", closeVoiceprintModal);
  $("#btn-vp-done")?.addEventListener("click", closeVoiceprintModal);
  $("#voiceprint-modal")?.addEventListener("click", (e) => { if (e.target.id === "voiceprint-modal") closeVoiceprintModal(); });
  $("#btn-vp-record")?.addEventListener("click", () => toggleVoiceprintEnrollmentRecording());
  $("#btn-vp-delete")?.addEventListener("click", async () => {
    if (!vpModalState) return;
    if (!confirm(`Usunąć zapisany wzór głosu dla „${vpModalState.displayName}”?`)) return;
    try {
      const r = await apiJson("/api/audio/biometrics/delete", {
        method: "POST",
        body: JSON.stringify({ person_id: vpModalState.personId }),
      });
      biometricsCache = r.biometrics || biometricsCache;
      syncPersonSelectorsAcrossUI();
      renderBiometricsCard();
      renderPersonsTable();
      if (activeTab === "persons") renderBiometricsHub();
      refreshVoiceprintModalStatus();
      $("#vp-feedback").innerHTML = '<div class="alert alert-info">🗑️ Usunięto wzór głosu.</div>';
      showToast(`Usunięto wzór głosu: ${vpModalState.displayName}`);
    } catch (err) {
      showToast(err.message, true);
    }
  });
  $("#tts-global-engine")?.addEventListener("change", () => {
    const eng = $("#tts-global-engine").value;
    renderTtsEngineCards(eng);
    populateTtsVoiceDropdown(eng, eng === globalTtsConfigCache?.engine ? globalTtsConfigCache?.voice : "");
  });
  $("#tts-engine-cards")?.addEventListener("click", (e) => {
    const card = e.target.closest && e.target.closest("[data-pick-tts-engine]");
    if (!card) return;
    const eng = card.getAttribute("data-pick-tts-engine");
    if (eng && $("#tts-global-engine")) {
      $("#tts-global-engine").value = eng;
      renderTtsEngineCards(eng);
      populateTtsVoiceDropdown(eng, eng === globalTtsConfigCache?.engine ? globalTtsConfigCache?.voice : "");
    }
  });
  $("#tts-global-speed")?.addEventListener("input", () => {
    setTtsSpeedUi($("#tts-global-speed").value);
  });
  $$("[data-tts-speed]").forEach((btn) =>
    btn.addEventListener("click", () => {
      setTtsSpeedUi(btn.getAttribute("data-tts-speed"));
    })
  );
  $("#btn-tts-test")?.addEventListener("click", () => testSelectedTtsVoice());
  $("#btn-tts-save-global")?.addEventListener("click", () => saveGlobalTtsConfig());
  $$(".chip[data-prompt]").forEach((btn) =>
    btn.addEventListener("click", () => {
      $("#chat-input").value = btn.dataset.prompt;
      $("#chat-form").dispatchEvent(new Event("submit"));
    })
  );

  // Overview & cross-tab shortcuts to Persons Directory
  $("#btn-overview-goto-bridges")?.addEventListener("click", () => switchTab("bridges"));
  $("#btn-overview-goto-persons")?.addEventListener("click", () => switchTab("persons"));
  $("#btn-overview-add-person")?.addEventListener("click", async () => {
    switchTab("persons");
    await loadPersonsTab();
    openPersonModal(null);
  });
  $("#btn-chat-goto-persons")?.addEventListener("click", () => switchTab("persons"));
  $("#btn-persons-goto-kg")?.addEventListener("click", () => switchTab("memory", "kg"));
  $("#btn-persons-goto-bridges")?.addEventListener("click", () => switchTab("bridges"));
  $("#btn-bridges-goto-persons")?.addEventListener("click", () => switchTab("persons"));
  $("#btn-config-goto-persons")?.addEventListener("click", () => switchTab("persons"));
  $("#btn-reset-cooldowns").addEventListener("click", async () => {
    const r = await apiJson("/api/gemini/reset-cooldowns", { method: "POST", body: "{}" });
    showToast(`Wyczyszczono ${r.cleared} cooldownów Gemini`);
    await loadOverview();
  });
  document.body.addEventListener("click", async (e) => {
    const t = e.target;
    try {
      if (t.dataset.toggleZone) {
      await apiJson("/api/privacy/zone", {
        method: "POST",
        body: JSON.stringify({ zone: t.dataset.toggleZone, private: t.dataset.next === "true" }),
      });
      showToast(`Zaktualizowano tryb prywatny dla strefy ${t.dataset.toggleZone}`);
      await loadOverview();
    } else if (t.dataset.restartSvc) {
      if (!confirm(`Zrestartować kontener ${t.dataset.restartSvc}?`)) return;
      showToast(`Restartuję ${t.dataset.restartSvc}…`);
      await apiJson("/api/docker/restart", { method: "POST", body: JSON.stringify({ service: t.dataset.restartSvc }) });
      showToast(`Zrestartowano ${t.dataset.restartSvc}`);
      await loadOverview();
    } else if (t.dataset.viewLog) {
      switchTab("audit", "logs");
      dockerLogsRawCache = "";
      await loadDockerLogs(t.dataset.viewLog);
    } else if (t.dataset.speakText) {
      await speakTextNow(t.dataset.speakText);
    } else if (t.dataset.copyText) {
      try {
        await navigator.clipboard.writeText(t.dataset.copyText);
        showToast("Skopiowano odpowiedź do schowka");
      } catch {
        showToast("Nie udało się skopiować", true);
      }
    } else if (t.closest && t.closest("[data-jump-browse]")) {
      const layer = t.closest("[data-jump-browse]").getAttribute("data-jump-browse");
      if (debugModeEnabled && layer) {
        switchSectionSubtab("memory", "browser");
        $("#browse-layer").value = layer;
        $("#browse-q").value = "";
        await loadMemoryBrowse();
        $("#memory-debug-browser")?.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    } else if (t.id === "btn-browse-clear-lineage") {
      $("#browse-q").value = "";
      $("#browse-zone").value = "";
      await loadMemoryBrowse();
    } else if (t.closest && t.closest("[data-open-lineage-layer]")) {
      const btn = t.closest("[data-open-lineage-layer]");
      await openLineageModal(btn.getAttribute("data-open-lineage-layer"), btn.getAttribute("data-open-lineage-id"));
    } else if (t.closest && t.closest("[data-lineage-jump]")) {
      const btn = t.closest("[data-lineage-jump]");
      closeLineageModal();
      if (activeTab !== "memory") switchTab("memory", "browser");
      else switchSectionSubtab("memory", "browser");
      if (debugModeEnabled) {
        $("#browse-layer").value = btn.getAttribute("data-lineage-jump");
        $("#browse-q").value = btn.getAttribute("data-lineage-q") || "";
        $("#browse-zone").value = "";
        if ($("#browse-scope")) $("#browse-scope").value = "";
        await loadMemoryBrowse();
        $("#memory-debug-browser")?.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    } else if (t.dataset.lineageLayer) {
      if (activeTab !== "memory") switchTab("memory", "browser");
      else switchSectionSubtab("memory", "browser");
      if (debugModeEnabled) {
        $("#browse-layer").value = t.dataset.lineageLayer;
        $("#browse-q").value = t.dataset.lineageQ || "";
        $("#browse-zone").value = "";
        if ($("#browse-scope")) $("#browse-scope").value = "";
        await loadMemoryBrowse();
        $("#memory-debug-browser")?.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    } else if (t.dataset.waAction) {
      const act = t.dataset.waAction;
      const user = $("#wa-user").value;
      if (act === "login_qr") {
        await openPairModal({ platform: "whatsapp", user, mode: "qr" });
      } else if (act === "login_phone") {
        await openPairModal({ platform: "whatsapp", user, mode: "phone" });
      } else {
        await triggerMatrixAction("whatsapp", act);
      }
    } else if (t.dataset.fbAction) {
      const act = t.dataset.fbAction;
      const user = $("#fb-user").value;
      if (act === "login_facebook" || act === "login_messenger") {
        await openPairModal({ platform: "messenger", user, mode: act === "login_messenger" ? "messenger" : "facebook" });
      } else {
        await triggerMatrixAction("messenger", act);
      }
    } else if (t.dataset.quickPair) {
      const plat = t.dataset.quickPair;
      const owner = t.dataset.owner || "przemek";
      await openPairModal({ platform: plat, user: owner, mode: plat === "whatsapp" ? "qr" : "facebook" });
    } else if (t.dataset.quickLogout) {
      const plat = t.dataset.quickLogout;
      const owner = t.dataset.owner || "przemek";
      if (!confirm(`Wylogować konto @${owner} z ${plat}?`)) return;
      if (plat === "whatsapp") $("#wa-user").value = owner;
      else $("#fb-user").value = owner;
      await triggerMatrixAction(plat, "logout");
      setTimeout(() => loadBridgesTab().catch(() => {}), 2000);
    } else if (t.dataset.acctBackfillDays !== undefined) {
      const dd = t.closest("details.archive-dd");
      if (dd) dd.open = false;
      const plat = t.dataset.acctBackfillPlat;
      const acctKey = t.dataset.acctBackfillKey || "all";
      const days = Number(t.dataset.acctBackfillDays);
      if ($("#bf-account") && Array.from($("#bf-account").options).some((o) => o.value === acctKey)) {
        $("#bf-account").value = acctKey;
      }
      if ($("#bf-days") && Array.from($("#bf-days").options).some((o) => o.value === String(days))) {
        $("#bf-days").value = String(days);
      }
      switchSectionSubtab("bridges", "backfill");
      await runBridgesBackfill({
        platforms: plat ? [plat] : ["whatsapp", "messenger", "signal"],
        account: acctKey,
        lookback_days: days,
        force: true,
      });
      $("#bridges-backfill-result")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } else if (t.dataset.quickBackfill) {
      switchSectionSubtab("bridges", "backfill");
      await runBridgesBackfill();
    } else if (t.dataset.signalQrBtn) {
      await openPairModal({
        platform: "signal",
        user: t.dataset.owner || "",
        mode: "qr",
        expectedPhone: t.dataset.expectedPhone || "",
      });
    } else if (t.dataset.signalLogoutNum) {
      const num = t.dataset.signalLogoutNum;
      const owner = t.dataset.owner || "";
      const who = owner ? ` (@${owner})` : "";
      if (!confirm(`Odłączyć konto Signal ${num}${who} z Alfreda?\n\nUsunie to tylko sesję Linked Device na serwerze Alfreda (konto na telefonie oraz konta innych domowników pozostaną nietknięte).`)) return;
      await apiJson("/api/bridges/signal/remove", {
        method: "POST",
        body: JSON.stringify({ number: num }),
      });
      showToast(`Odłączono konto Signal ${num}`);
      await loadBridgesTab();
    } else if (t.dataset.pickDelChat) {
      switchTab("cleanup", "chat");
      $("#del-chat-platform").value = t.dataset.pickDelChat;
      $("#del-chat-name").value = t.dataset.chatName || "";
      await runDeleteChatMessages(true);
    } else if (t.dataset.quickDelPlatform) {
      switchTab("cleanup", "chat");
      $("#del-chat-platform").value = t.dataset.quickDelPlatform;
      $("#del-chat-name").value = "";
      await runDeleteChatMessages(true);
    } else if (t.dataset.editItemLayer && t.dataset.editItemId) {
      openEditItemModal(t.dataset.editItemLayer, t.dataset.editItemId);
    } else if (t.dataset.delItemLayer && t.dataset.delItemId) {
      await deleteMemoryItems(t.dataset.delItemLayer, [t.dataset.delItemId]);
    } else if (t.dataset.digestAct && t.dataset.digestId) {
      await apiJson("/api/proactive/digests/status", {
        method: "POST",
        body: JSON.stringify({ id: Number(t.dataset.digestId), action: t.dataset.digestAct }),
      });
      showToast(t.dataset.digestAct === "done" ? "Oznaczono jako zrobione ✓" : (t.dataset.digestAct === "snooze" ? "Przełożono na jutro (+24h) 💤" : "Zaktualizowano zadanie"));
      if (activeTab === "proactive") await loadProactiveTab(false);
      else if (activeTab === "memory") await loadMemoryBrowse();
    } else if (t.closest && t.closest("[data-lightbox-msg]")) {
      const mid = t.closest("[data-lightbox-msg]").getAttribute("data-lightbox-msg");
      if (mid) openMediaLightbox(mid);
    } else if (t.closest && t.closest("[data-msg-kind-chip]")) {
      const chip = t.closest("[data-msg-kind-chip]");
      const qv = chip.getAttribute("data-msg-kind-chip") || "";
      $("#browse-layer").value = "messages";
      $("#browse-q").value = qv;
      if (window.AlfredListKit?.withLoading) {
        await window.AlfredListKit.withLoading("#browse-tbody", () => loadMemoryBrowse(), { buttons: [chip], isChip: true, label: "⏳ Filtrowanie…", minMs: 160 });
      } else {
        await loadMemoryBrowse();
      }
    } else if (t.closest && t.closest("[data-goto-tab]")) {
      const tb = t.closest("[data-goto-tab]").getAttribute("data-goto-tab");
      if (tb) switchTab(tb);
    } else if (t.closest && t.closest("[data-open-cluster]")) {
      const cid = t.closest("[data-open-cluster]").getAttribute("data-open-cluster");
      await openUnknownClusterInBiometrics(cid);
    } else if (t.closest && t.closest("[data-open-person]")) {
      const pid = t.closest("[data-open-person]").getAttribute("data-open-person");
      await openPersonInDirectory(pid, { edit: false });
    } else if (t.closest && t.closest("[data-open-person-edit]")) {
      const pid = t.closest("[data-open-person-edit]").getAttribute("data-open-person-edit");
      await openPersonInDirectory(pid, { edit: true });
    } else if (t.closest && t.closest("[data-person-merge]")) {
      const pid = t.closest("[data-person-merge]").getAttribute("data-person-merge");
      openPersonMergeModal(pid);
    } else if (t.closest && t.closest("[data-open-person-memory]")) {
      const pid = t.closest("[data-open-person-memory]").getAttribute("data-open-person-memory");
      await openPersonMemory(pid, "messages");
    } else if (t.closest && t.closest("[data-open-person-kg]")) {
      const pid = t.closest("[data-open-person-kg]").getAttribute("data-open-person-kg");
      await openPersonInKg(pid);
    } else if (t.closest && t.closest("[data-vp-play-url]")) {
      const url = t.closest("[data-vp-play-url]").getAttribute("data-vp-play-url");
      if (url) {
        const a = new Audio(url);
        a.play().catch((err) => showToast(`Nie udało się odtworzyć próbki: ${err.message}`, true));
      }
    } else if (t.closest && t.closest("[data-vp-del-sample]")) {
      const sid = t.closest("[data-vp-del-sample]").getAttribute("data-vp-del-sample");
      if (vpModalState && sid && confirm("Usunąć tę próbkę WAV i przeliczyć wzór głosu z pozostałych próbek?")) {
        try {
          const r = await apiJson("/api/audio/biometrics/sample/delete", {
            method: "POST",
            body: JSON.stringify({ person_id: vpModalState.personId, sample_id: sid }),
          });
          biometricsCache = r.biometrics || biometricsCache;
          syncPersonSelectorsAcrossUI();
          renderBiometricsCard();
          renderPersonsTable();
          if (activeTab === "persons") renderBiometricsHub();
          refreshVoiceprintModalStatus();
          showToast("🗑️ Usunięto próbkę WAV i przeliczono wzór głosu");
        } catch (err) {
          showToast(err.message, true);
        }
      }
    } else if (t.closest && t.closest("[data-vp-open]")) {
      const el = t.closest("[data-vp-open]");
      openVoiceprintModal(el.getAttribute("data-vp-open"), el.getAttribute("data-vp-name"));
    } else if (t.closest && t.closest("[data-chat-as-person]")) {
      const pid = t.closest("[data-chat-as-person]").getAttribute("data-chat-as-person");
      switchTab("chat");
      syncPersonSelectorsAcrossUI();
      if ($("#chat-speaker") && Array.from($("#chat-speaker").options).some((o) => o.value === pid)) {
        $("#chat-speaker").value = pid;
        saveChatPrefs();
      }
      $("#chat-input")?.focus();
    } else if (t.closest && t.closest("[data-unlink-pid]")) {
      const btn = t.closest("[data-unlink-pid]");
      const pid = btn.getAttribute("data-unlink-pid");
      const fld = btn.getAttribute("data-unlink-field");
      const val = btn.getAttribute("data-unlink-val");
      if (!confirm(`Odpiąć „${val}” od osoby ${pid}?`)) return;
      await apiJson("/api/persons/unlink-contact", {
        method: "POST",
        body: JSON.stringify({ person_id: pid, field: fld, value: val }),
      });
      showToast(`Odpięto „${val}”`);
      await loadPersonsTab();
    } else if (t.closest && t.closest("[data-quick-link-name]")) {
      const btn = t.closest("[data-quick-link-name]");
      if (!personsCache.length) await loadPersonsDirectorySilent();
      openQuickLinkModal({
        platform: btn.getAttribute("data-quick-link-plat") || "whatsapp",
        senderId: btn.getAttribute("data-quick-link-sid") || "",
        senderName: btn.getAttribute("data-quick-link-name") || "",
      });
    } else if (t.closest && t.closest("[data-create-person-from-kg]")) {
      const btn = t.closest("[data-create-person-from-kg]");
      const nm = btn.getAttribute("data-create-person-from-kg") || "";
      const als = (btn.getAttribute("data-create-person-aliases") || "").split(",").map((x) => x.trim()).filter(Boolean);
      openPersonModal({
        person_id: "",
        display_name: nm,
        relation: "znajomy",
        grammatical_gender: nm.toLowerCase().endsWith("a") ? "f" : "m",
        voice_access: "none",
        phone_number: "",
        phone_numbers: [],
        signal_id: "",
        whatsapp_ids: [],
        messenger_ids: [],
        messenger_names: [],
        aliases: als,
        name_forms: {},
        address_form: "ty",
        notes: "",
      });
      $("#pf-person-id").disabled = false;
    } else if (t.dataset.personEdit) {
      const p = personsCache.find((x) => x.person_id === t.dataset.personEdit);
      if (p) openPersonModal(p);
    } else if (t.dataset.personDel) {
      const pid = t.dataset.personDel;
      const pname = t.dataset.personName || pid;
      if (!confirm(`Usunąć „${pname}” (${pid}) z katalogu osób?`)) return;
      await apiJson("/api/persons/delete", { method: "POST", body: JSON.stringify({ person_id: pid }) });
      showToast(`Usunięto osobę: ${pname}`);
      await loadPersonsTab();
    } else if (t.dataset.linkContactIdx !== undefined) {
      const idx = Number(t.dataset.linkContactIdx);
      const c = contactsCache[idx];
      const sel = document.querySelector(`.contact-link-select[data-contact-idx="${idx}"]`);
      const targetPid = sel ? sel.value : "";
      if (!c || !targetPid) { showToast("Wybierz najpierw osobę z listy obok kontaktu", true); return; }
      const r = await apiJson("/api/persons/link-contact", {
        method: "POST",
        body: JSON.stringify({
          person_id: targetPid,
          platform: c.platform,
          contact_id: c.contact_id,
          contact_name: c.display_name,
          phone: c.phone,
        }),
      });
      showToast(`Przypisano „${c.display_name}” → ${r.person.display_name} (zmapowano ${r.remap?.mapped ?? 0} wiad.)`);
      await loadPersonsTab();
    } else if (t.dataset.createPersonContactIdx !== undefined) {
      const idx = Number(t.dataset.createPersonContactIdx);
      const c = contactsCache[idx];
      if (!c) return;
      openPersonModal({
        person_id: "",
        display_name: c.display_name || c.phone || c.contact_id,
        relation: "znajomy",
        grammatical_gender: "m",
        voice_access: "none",
        phone_number: c.phone || "",
        phone_numbers: c.phone ? [c.phone] : [],
        signal_id: c.phone || (c.platform === "signal" ? c.contact_id : ""),
        whatsapp_ids: c.platform === "whatsapp" && c.contact_id ? [c.contact_id] : [],
        messenger_ids: c.platform === "messenger" && c.contact_id ? [c.contact_id] : [],
        messenger_names: c.platform === "messenger" && c.display_name ? [c.display_name] : [],
        aliases: [],
        name_forms: {},
        address_form: "ty",
        notes: "",
      });
      $("#pf-person-id").disabled = false;
    } else if (t.dataset.kgEditEntity) {
      const ent = kgCache.entities.find((x) => String(x.entity_id) === t.dataset.kgEditEntity);
      if (ent) {
        switchKgSubtab("entities");
        const dr = $("#kg-entity-form-drawer");
        if (dr) dr.open = true;
        $("#kg-entity-id").value = ent.entity_id;
        $("#kg-entity-kind").value = ent.kind;
        $("#kg-entity-name").value = ent.name;
        $("#kg-entity-aliases").value = (ent.aliases || []).join(", ");
        $("#btn-kg-entity-save").textContent = "💾 Zaktualizuj encję";
        $("#btn-kg-entity-cancel").classList.remove("hidden");
        $("#kg-entity-name").scrollIntoView({ behavior: "smooth", block: "center" });
        $("#kg-entity-name").focus();
      }
    } else if (t.dataset.kgDelEntity) {
      const nm = t.dataset.kgName || "#" + t.dataset.kgDelEntity;
      if (!confirm(`Usunąć encję „${nm}” z Grafu Wiedzy?`)) return;
      const delRels = confirm(`Usunąć również relacje powiązane z „${nm}”? (Anuluj = usuń samą encję)`);
      const r = await apiJson("/api/kg/entity/delete", {
        method: "POST",
        body: JSON.stringify({ entity_id: Number(t.dataset.kgDelEntity), delete_relations: delRels }),
      });
      showToast(`Usunięto encję „${nm}” (usunięte relacje: ${r.relations_deleted ?? 0})`);
      await loadKG();
    } else if (t.dataset.kgEditRel) {
      const rel = kgCache.relations.find((x) => String(x.relation_id) === t.dataset.kgEditRel);
      if (rel) {
        switchKgSubtab("relations");
        const dr = $("#kg-rel-form-drawer");
        if (dr) dr.open = true;
        $("#kg-rel-id").value = rel.relation_id;
        $("#kg-rel-subject").value = rel.subject_name;
        $("#kg-rel-predicate").value = rel.predicate;
        $("#kg-rel-object").value = rel.object_name;
        $("#kg-rel-confirmed").checked = !!rel.confirmed;
        $("#btn-kg-rel-save").textContent = "💾 Zaktualizuj relację";
        $("#btn-kg-rel-cancel").classList.remove("hidden");
        $("#kg-rel-predicate").scrollIntoView({ behavior: "smooth", block: "center" });
        $("#kg-rel-predicate").focus();
      }
    } else if (t.dataset.kgToggleRel || (t.closest && t.closest("[data-kg-toggle-rel]"))) {
      const btn = t.dataset.kgToggleRel ? t : t.closest("[data-kg-toggle-rel]");
      const rel = kgCache.relations.find((x) => String(x.relation_id) === btn.dataset.kgToggleRel);
      if (rel) {
        await apiJson("/api/kg/relation/save", {
          method: "POST",
          body: JSON.stringify({
            relation_id: rel.relation_id,
            subject_name: rel.subject_name,
            predicate: rel.predicate,
            object_name: rel.object_name,
            confirmed: !rel.confirmed,
          }),
        });
        await loadKG();
      }
    } else if (t.dataset.kgDelRel) {
      if (!confirm("Usunąć tę relację z Grafu Wiedzy?")) return;
      await apiJson("/api/kg/relation/delete", {
        method: "POST",
        body: JSON.stringify({ relation_id: Number(t.dataset.kgDelRel) }),
      });
      showToast("Usunięto relację z Grafu Wiedzy");
      await loadKG();
    } else if (t.dataset.reclLayer) {
      const lay = t.dataset.reclLayer;
      const id = t.dataset.reclId;
      let label = `#${id}`;
      let scope = "HOUSEHOLD";
      let flags = [];
      let hidden_from = [];
      let known_to = [];
      if (lay === "kg_entity") {
        const ent = kgCache.entities.find((x) => String(x.entity_id) === String(id));
        if (ent) { label = `${ent.kind}: ${ent.name}`; scope = ent.scope || "HOUSEHOLD"; }
      } else if (lay === "kg_relation") {
        const rel = kgCache.relations.find((x) => String(x.relation_id) === String(id)) || browseRowsCache[String(id)];
        if (rel) {
          label = `${rel.subject_name || rel.subject} → ${rel.predicate} → ${rel.object_name || rel.object}`;
          scope = rel.scope || "HOUSEHOLD";
        }
      } else {
        const row = browseRowsCache[String(id)];
        if (row) {
          label = row.content || row.topic || row.text || `#${id}`;
          scope = row.scope || "HOUSEHOLD";
          flags = row.flags || [];
          hidden_from = row.hidden_from || [];
          known_to = row.known_to || [];
        }
      }
      await openReclassifyModal({ layer: lay, itemId: id, label, scope, flags, hidden_from, known_to });
    } else if (t.closest && t.closest("[data-pick-preset]")) {
      const btn = t.closest("[data-pick-preset]");
      const pid = btn.getAttribute("data-pick-preset");
      const presets = await ensureVisibilityPresets();
      const pr = presets.find((x) => x.id === pid);
      if (pr && reclState) {
        reclState.selectedPreset = pr.id;
        $$(".recl-preset-btn").forEach((b) => b.classList.toggle("selected", b.getAttribute("data-pick-preset") === pid));
        $("#recl-scope").value = pr.scope || "HOUSEHOLD";
        $$(".recl-flag").forEach((cb) => { cb.checked = (pr.flags || []).includes(cb.value); });
        $("#recl-hidden-from").value = (pr.hidden_from || []).join(", ");
        await refreshReclassifyPreview();
      }
    } else if (t.closest && t.closest("[data-kg-toggle-kind]")) {
      const k = t.closest("[data-kg-toggle-kind]").getAttribute("data-kg-toggle-kind");
      const exp = ensureKgExplorer();
      if (exp && k) {
        exp.setSetting("toggleKind", k);
        renderKgLegend();
      }
    } else if (t.closest && t.closest("[data-kg-flyto-node]")) {
      const nm = t.closest("[data-kg-flyto-node]").getAttribute("data-kg-flyto-node");
      const exp = ensureKgExplorer();
      if (exp && nm) {
        exp.flyToNode(nm);
        $("#kg-jump-dropdown")?.classList.add("hidden");
      }
    } else if (t.closest && t.closest("[data-kg-flyto-edge]")) {
      const rid = t.closest("[data-kg-flyto-edge]").getAttribute("data-kg-flyto-edge");
      const exp = ensureKgExplorer();
      if (exp && rid) {
        exp.flyToEdgeById(rid);
        $("#kg-card")?.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    } else if (t.closest && t.closest("[data-kg-lod]")) {
      const lvl = Number(t.closest("[data-kg-lod]").getAttribute("data-kg-lod"));
      const exp = ensureKgExplorer();
      if (exp) {
        if ($("#kg-lod-mode")) $("#kg-lod-mode").value = "auto";
        exp.jumpToLod(lvl);
      }
    } else if (t.id === "btn-kg-clear-path") {
      ensureKgExplorer()?.clearPath(true);
    } else if (t.dataset.kgRunPath) {
      const targetId = $("#kg-path-target")?.value;
      if (targetId) ensureKgExplorer()?.findShortestPath(t.dataset.kgRunPath, targetId);
    } else if (t.dataset.kgAddRelFrom) {
      switchKgSubtab("relations");
      const dr = $("#kg-rel-form-drawer");
      if (dr) dr.open = true;
      resetKgRelForm();
      $("#kg-rel-subject").value = t.dataset.kgAddRelFrom;
      $("#kg-rel-predicate").scrollIntoView({ behavior: "smooth", block: "center" });
      $("#kg-rel-predicate").focus();
    } else if (t.dataset.kgMergeSrc) {
      const srcId = Number(t.dataset.kgMergeSrc);
      const srcName = t.dataset.kgMergeName || `#${srcId}`;
      const dstSel = $("#kg-merge-target");
      const dstId = Number(dstSel?.value || 0);
      const dstName = dstSel?.options[dstSel.selectedIndex]?.text || `#${dstId}`;
      if (!dstId) return;
      if (!confirm(`Scalić „${srcName}” do „${dstName}”? Wszystkie relacje i aliasy zostaną przeniesione, a „${srcName}” zostanie usunięte.`)) return;
      const r = await apiJson("/api/kg/entity/merge", {
        method: "POST",
        body: JSON.stringify({ source_entity_id: srcId, target_entity_id: dstId }),
      });
      showToast(`Scalono „${r.removed_entity_name}” → „${r.merged_into_name}” (relacje: ${r.relations_updated})`);
      await loadKG();
      ensureKgExplorer()?.flyToNode(r.merged_into_name);
    } else if (t.closest && t.closest("[data-kg-subtab]")) {
      switchKgSubtab(t.closest("[data-kg-subtab]").getAttribute("data-kg-subtab"));
    } else if (t.dataset.kgEgoNode) {
      const exp = ensureKgExplorer();
      if (exp) {
        $("#kg-layout").value = "ego";
        $("#btn-kg-physics")?.classList.remove("active");
        exp.applyLayout("ego", t.dataset.kgEgoNode);
      }
    } else if (t.dataset.kgPinNode) {
      const exp = ensureKgExplorer();
      if (exp && exp.selectedNode) {
        exp.togglePinSelected();
        exp.selectNodeById(exp.selectedNode.id, true);
      }
    } else if (t.dataset.kgFilterName) {
      $("#kg-filter-q").value = t.dataset.kgFilterName;
      await loadKG();
    } else if (t.closest && t.closest("[data-kg-focus]")) {
      const nodeEl = t.closest("[data-kg-focus]");
      $("#kg-filter-q").value = nodeEl.getAttribute("data-kg-focus") || "";
      await loadKG();
    }
    } catch (err) {
      showToast(err.message || "Błąd operacji", true);
    }
  });

  // Memory & Manual Dreaming Triggers (Model + Date Range + Presets)
  $("#btn-dreaming-refresh").addEventListener("click", () => loadDreamingStatus().catch((e) => showToast(e.message, true)));
  $("#dream-model-select")?.addEventListener("change", () => updateDreamingControlHints());
  $$(".dream-preset-btn").forEach((btn) => {
    btn.addEventListener("click", () => applyDreamingRangePreset(btn.dataset.preset || "7d", Number(btn.dataset.days || 0)));
  });
  ["#dream-date-from", "#dream-date-to"].forEach((sel) => {
    $(sel)?.addEventListener("change", () => {
      dreamingSelectedPreset = "custom";
      $$(".dream-preset-btn").forEach((b) => b.classList.remove("is-active"));
      updateDreamingControlHints();
    });
  });
  applyDreamingRangePreset("7d", 7);

  const _dreamConfirmMsg = (stageLabel, common) => {
    const rng = getDreamingRangeLabel();
    if (common.engine === "qwen-flash") {
      return `Uruchomić ${stageLabel} (${rng}) na Qwen3.8-Flash-Next? Bocian zostanie zatrzymany na ok. 7–10 min i automatycznie przywrócony po zakończeniu.`;
    }
    return "";
  };

  $("#btn-dream-l1-l2").addEventListener("click", () => {
    const common = buildDreamingCommonPayload();
    triggerManualDreaming(
      "/api/dreaming/l1-to-l2",
      {
        ...common,
        max_batches: Number($("#dream-l1-batches")?.value || 8),
        include_chats: !!$("#dream-l1-chats")?.checked,
      },
      _dreamConfirmMsg("kompresję L1 → L2", common)
    ).catch((e) => showToast(e.message, true));
  });
  $("#btn-dream-l2-l3").addEventListener("click", () => {
    const common = buildDreamingCommonPayload();
    triggerManualDreaming(
      "/api/dreaming/l2-to-l3",
      {
        ...common,
        force: !!$("#dream-l2-force")?.checked,
      },
      _dreamConfirmMsg("konsolidację L2 → L3 + KG", common)
    ).catch((e) => showToast(e.message, true));
  });
  $("#btn-dream-weekly").addEventListener("click", () => {
    const common = buildDreamingCommonPayload();
    triggerManualDreaming(
      "/api/dreaming/weekly",
      {
        ...common,
        only_pending: !!$("#dream-weekly-only-pending")?.checked,
      },
      _dreamConfirmMsg("Weekly Dreaming", common)
    ).catch((e) => showToast(e.message, true));
  });
  $("#btn-dream-full")?.addEventListener("click", () => {
    const common = buildDreamingCommonPayload();
    triggerManualDreaming(
      "/api/dreaming/full",
      {
        ...common,
        max_batches: Number($("#dream-l1-batches")?.value || 8),
        include_chats: !!$("#dream-l1-chats")?.checked,
        force: !!$("#dream-l2-force")?.checked,
      },
      _dreamConfirmMsg("Pełny Dreaming (L1 → L2 → L3)", common)
    ).catch((e) => showToast(e.message, true));
  });
  $$(".preset-range").forEach((b) => b.addEventListener("click", () => setPresetRange(Number(b.dataset.mins))));
  $("#btn-purge-preview").addEventListener("click", () => runPurge(true).catch((e) => showToast(e.message, true)));
  $("#btn-purge-exec").addEventListener("click", () => {
    if (!confirm("Czy na pewno trwale usunąć wybrane rozmowy z podanego zakresu dat? (Sejfy PRIVATE:* pozostaną nietknięte.)")) return;
    runPurge(false).catch((e) => showToast(e.message, true));
  });
  $("#browse-layer").addEventListener("change", () => {
    try { sessionStorage.setItem("alfred_browse_layer", $("#browse-layer").value); } catch {}
    if (window.AlfredListKit?.withLoading) {
      window.AlfredListKit.withLoading("#browse-tbody", () => loadMemoryBrowse(), { label: "⏳ Ładowanie warstwy…", minMs: 160 }).catch((e) => showToast(e.message, true));
    } else {
      loadMemoryBrowse().catch((e) => showToast(e.message, true));
    }
  });
  _wireSearch({
    controls: ["#browse-scope", "#browse-zone", "#browse-date-from", "#browse-date-to", "#browse-q"],
    button: "#btn-browse",
    target: "#browse-tbody",
    label: "⏳ Przeszukiwanie pamięci…",
    onSearch: () => {
      try { if ($("#browse-scope")) sessionStorage.setItem("alfred_browse_scope", $("#browse-scope").value); } catch {}
      return loadMemoryBrowse().catch((e) => showToast(e.message, true));
    },
  });
  $("#btn-browse-batch-clear")?.addEventListener("click", () => {
    browseSelectedIds.clear();
    $$(".browse-row-chk, #browse-chk-all").forEach((c) => { c.checked = false; });
    updateBrowseBatchBar();
  });
  $("#btn-browse-batch-recl")?.addEventListener("click", async () => {
    const ids = Array.from(browseSelectedIds);
    if (!ids.length) return;
    const layer = $("#browse-layer").value;
    await openReclassifyModal({
      layer,
      itemIds: ids,
      label: `${ids.length} zaznaczonych pozycji (${layer.toUpperCase()})`,
      scope: "HOUSEHOLD",
    });
  });
  $("#btn-browse-batch-del")?.addEventListener("click", async () => {
    const ids = Array.from(browseSelectedIds);
    if (!ids.length) return;
    await deleteMemoryItems($("#browse-layer").value, ids);
  });
  $("#btn-browse-batch-confirm")?.addEventListener("click", async () => {
    const ids = Array.from(browseSelectedIds).map((x) => Number(x)).filter((n) => Number.isFinite(n) && n > 0);
    if (!ids.length) return;
    if (!confirm(`Zatwierdzić ${ids.length} zaznaczonych faktów L3?`)) return;
    const r = await apiJson("/api/memory/inbox/bulk-facts", {
      method: "POST",
      body: JSON.stringify({ action: "confirm", dry_run: false, fact_ids: ids }),
    });
    showToast(`✅ Zatwierdzono ${r.affected_count ?? ids.length} faktów L3`);
    browseSelectedIds.clear();
    updateBrowseBatchBar();
    await loadMemoryBrowse();
    if (window.AlfredExt?.loadKnowledgeInbox) window.AlfredExt.loadKnowledgeInbox().catch(() => {});
  });
  $("#btn-browse-batch-done")?.addEventListener("click", async () => {
    const ids = Array.from(browseSelectedIds);
    if (!ids.length) return;
    for (const id of ids) {
      await apiJson("/api/proactive/digests/status", { method: "POST", body: JSON.stringify({ id: Number(id), action: "done" }) });
    }
    showToast(`Oznaczono ${ids.length} spraw jako zrobione ✓`);
    await loadMemoryBrowse();
  });
  $("#btn-browse-batch-snooze")?.addEventListener("click", async () => {
    const ids = Array.from(browseSelectedIds);
    if (!ids.length) return;
    for (const id of ids) {
      await apiJson("/api/proactive/digests/status", { method: "POST", body: JSON.stringify({ id: Number(id), action: "snooze" }) });
    }
    showToast(`Przełożono ${ids.length} spraw na jutro (+24h) 💤`);
    await loadMemoryBrowse();
  });
  $("#btn-browse-batch-dismiss")?.addEventListener("click", async () => {
    const ids = Array.from(browseSelectedIds);
    if (!ids.length) return;
    if (!confirm(`Odrzucić ${ids.length} zaznaczonych spraw z czatów?`)) return;
    for (const id of ids) {
      await apiJson("/api/proactive/digests/status", { method: "POST", body: JSON.stringify({ id: Number(id), action: "dismissed" }) });
    }
    showToast(`Odrzucono ${ids.length} spraw ✖`);
    await loadMemoryBrowse();
  });

  // Persons Directory, Search/Filter, Quick-Link & Contact Mapping Modal controls
  $("#btn-person-add")?.addEventListener("click", () => openPersonModal(null));
  $("#btn-persons-merge-open")?.addEventListener("click", () => openPersonMergeModal(null));
  $("#btn-person-merge-close")?.addEventListener("click", closePersonMergeModal);
  $("#btn-person-merge-cancel")?.addEventListener("click", closePersonMergeModal);
  $("#person-merge-modal")?.addEventListener("click", (e) => {
    if (e.target === $("#person-merge-modal")) closePersonMergeModal();
  });
  $("#pm-source")?.addEventListener("change", () => previewPersonMerge().catch(() => {}));
  $("#pm-target")?.addEventListener("change", () => previewPersonMerge().catch(() => {}));
  $("#pm-merge-vp")?.addEventListener("change", () => previewPersonMerge().catch(() => {}));
  $("#pm-merge-kg")?.addEventListener("change", () => previewPersonMerge().catch(() => {}));
  $("#btn-pm-swap")?.addEventListener("click", () => {
    const s = $("#pm-source");
    const d = $("#pm-target");
    if (!s || !d || !d.value || d.value === "przemek" || d.value === "marta") return;
    const prevS = s.value;
    s.value = d.value;
    d.value = prevS;
    previewPersonMerge().catch(() => {});
  });
  $("#btn-person-merge-confirm")?.addEventListener("click", () => submitPersonMerge().catch((err) => showToast(err.message, true)));
  _wireSearch({
    controls: ["#persons-search", "#persons-relation-filter"],
    button: "#btn-persons-search",
    target: "#persons-tbody",
    label: "⏳ Filtrowanie katalogu…",
    onSearch: renderPersonsTable,
  });
  $("#btn-person-modal-close")?.addEventListener("click", closePersonModal);
  $("#btn-person-modal-cancel")?.addEventListener("click", closePersonModal);
  $("#person-modal")?.addEventListener("click", (e) => {
    if (e.target === $("#person-modal")) closePersonModal();
  });
  $("#person-form")?.addEventListener("submit", (e) => savePersonForm(e).catch((err) => showToast(err.message, true)));
  $("#btn-ql-close")?.addEventListener("click", closeQuickLinkModal);
  $("#btn-ql-cancel")?.addEventListener("click", closeQuickLinkModal);
  $("#quick-link-person-modal")?.addEventListener("click", (e) => {
    if (e.target === $("#quick-link-person-modal")) closeQuickLinkModal();
  });
  $("#btn-ql-confirm")?.addEventListener("click", () => submitQuickLinkModal().catch((err) => showToast(err.message, true)));
  $("#btn-ql-create-new")?.addEventListener("click", () => {
    const ctx = quickLinkCtx ? { ...quickLinkCtx } : { platform: "whatsapp", senderId: "", senderName: "", phone: "" };
    const ph = ($("#ql-phone-input")?.value || ctx.phone || "").trim();
    closeQuickLinkModal();
    openPersonModal({
      person_id: "",
      display_name: ctx.senderName || ph || ctx.senderId,
      relation: "znajomy",
      grammatical_gender: (ctx.senderName || "").toLowerCase().endsWith("a") ? "f" : "m",
      voice_access: "none",
      phone_number: ph,
      phone_numbers: ph ? [ph] : [],
      signal_id: ph || (ctx.platform === "signal" ? ctx.senderId : ""),
      whatsapp_ids: ctx.platform === "whatsapp" && ctx.senderId ? [ctx.senderId] : [],
      messenger_ids: ctx.platform === "messenger" && ctx.senderId ? [ctx.senderId] : [],
      messenger_names: ctx.platform === "messenger" && ctx.senderName ? [ctx.senderName] : [],
      aliases: [],
      name_forms: {},
      address_form: "ty",
      notes: "",
    });
    $("#pf-person-id").disabled = false;
  });
  $("#btn-persons-remap")?.addEventListener("click", async () => {
    try {
      const r = await apiJson("/api/persons/remap-messages", { method: "POST", body: JSON.stringify({ normalize_sender_names: true, reclassify_scopes: true }) });
      const rm = r.remap || {};
      $("#persons-action-result").innerHTML = `<div class="alert alert-ok">
        ✅ Przemapowano archiwum wiadomości: sprawdzono <strong>${rm.checked ?? 0}</strong>, dopasowano do osób <strong>${rm.mapped ?? 0}</strong>, ujednolicono nazw nadawców: <strong>${rm.display_names_cleaned ?? 0}</strong>.
      </div>`;
      showToast(`Zmapowano ${rm.mapped ?? 0} wiadomości do katalogu osób`);
      await loadPersonsTab();
    } catch (e) {
      showToast(e.message, true);
    }
  });
  $("#btn-contacts-refresh")?.addEventListener("click", () => loadBridgeContactsDiscovery().catch((e) => showToast(e.message, true)));
  _wireSearch({
    controls: ["#contacts-platform-filter", "#contacts-only-unmapped", "#contacts-search"],
    button: "#btn-contacts-search",
    target: "#contacts-discovery-tbody",
    label: "⏳ Skanowanie kontaktów…",
    onSearch: () => loadBridgeContactsDiscovery().catch((e) => showToast(e.message, true)),
  });

  // Media Lightbox Modal controls
  $("#btn-lightbox-close")?.addEventListener("click", closeMediaLightbox);
  $("#media-lightbox-modal")?.addEventListener("click", (e) => {
    if (e.target === $("#media-lightbox-modal")) closeMediaLightbox();
  });

  // Edit Item Modal handlers
  $("#btn-edit-item-close")?.addEventListener("click", closeEditItemModal);
  $("#btn-edit-item-cancel")?.addEventListener("click", closeEditItemModal);
  $("#edit-item-modal")?.addEventListener("click", (e) => {
    if (e.target === $("#edit-item-modal")) closeEditItemModal();
  });
  $("#edit-item-form")?.addEventListener("submit", (e) => saveEditItem(e).catch((err) => showToast(err.message, true)));

  // Dedicated Cleanup Tab (System → Usuwanie danych) controls
  $("#btn-memory-goto-cleanup")?.addEventListener("click", () => { switchTab("system", "cleanup"); switchCleanupSubtab("selective"); });
  $("#btn-bridges-goto-logins")?.addEventListener("click", () => { switchTab("system", "cleanup"); switchCleanupSubtab("logins"); });
  $$("#cleanup-subtabs .subtab-btn").forEach((b) =>
    b.addEventListener("click", () => switchCleanupSubtab(b.dataset.cleanupSubtab))
  );
  $$("[data-sel-preset]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const p = btn.dataset.selPreset;
      const memSet = new Set(["l1", "l2", "l3", "kg"]);
      const chatSet = new Set(["messages", "digests"]);
      $$(".sel-wipe-cat").forEach((cb) => {
        if (p === "all") cb.checked = true;
        else if (p === "none") cb.checked = false;
        else if (p === "memory") cb.checked = memSet.has(cb.value);
        else if (p === "chats") cb.checked = chatSet.has(cb.value);
      });
      if ($("#sel-wipe-webchat")) $("#sel-wipe-webchat").checked = p === "all";
      $("#btn-sel-wipe-exec").disabled = true;
    });
  });
  $$(".sel-wipe-cat, #sel-wipe-webchat, #sel-wipe-include-vaults").forEach((el) => {
    el.addEventListener("change", () => { $("#btn-sel-wipe-exec").disabled = true; });
  });
  $("#btn-sel-wipe-preview")?.addEventListener("click", () => runSelectiveWipe(true).catch((e) => showToast(e.message, true)));
  $("#btn-sel-wipe-exec")?.addEventListener("click", () => {
    if (!confirm("Trwale usunąć zaznaczone kategorie danych? Domownicy i loginy czatów pozostaną zachowane.")) return;
    runSelectiveWipe(false).catch((e) => showToast(e.message, true));
  });
  $$(".preset-range-older").forEach((btn) => {
    btn.addEventListener("click", () => {
      const days = Number(btn.dataset.days || 30);
      const end = new Date(Date.now() - days * 86400 * 1000);
      const start = new Date(2015, 0, 1, 0, 0);
      $("#purge-start").value = toLocalDatetimeInput(start);
      $("#purge-end").value = toLocalDatetimeInput(end);
      $("#btn-purge-exec").disabled = true;
      $("#purge-result").innerHTML = "";
    });
  });

  document.body.addEventListener("change", async (e) => {
    const t = e.target;
    if (t && t.dataset && t.dataset.digestRecur) {
      try {
        await apiJson("/api/proactive/digests/status", {
          method: "POST",
          body: JSON.stringify({ id: Number(t.dataset.digestRecur), action: "recurrence_only", recurrence: t.value }),
        });
        showToast(`Zmieniono cykl zadania na: ${t.value}`);
        if (activeTab === "proactive") await loadProactiveTab(false);
      } catch (err) {
        showToast(err.message, true);
      }
      return;
    }
    if (t && t.id === "browse-chk-all") {
      browseSelectedIds.clear();
      $$(".browse-row-chk").forEach((cb) => {
        cb.checked = t.checked;
        if (t.checked) browseSelectedIds.add(cb.value);
      });
      updateBrowseBatchBar();
    } else if (t && t.classList && t.classList.contains("browse-row-chk")) {
      if (t.checked) browseSelectedIds.add(t.value);
      else browseSelectedIds.delete(t.value);
      updateBrowseBatchBar();
    }
  });

  // Per-platform / per-chat message archive deletion (in Memory tab)
  $("#btn-del-chat-preview").addEventListener("click", () => runDeleteChatMessages(true).catch((e) => showToast(e.message, true)));
  $("#btn-del-chat-exec").addEventListener("click", () => {
    if (!confirm("Trwale usunąć wybrane wiadomości i streszczenia z archiwum? Loginy aplikacji czatowych pozostaną zachowane.")) return;
    runDeleteChatMessages(false).catch((e) => showToast(e.message, true));
  });
  $("#del-chat-platform").addEventListener("change", () => { $("#btn-del-chat-exec").disabled = true; });
  $("#del-chat-name").addEventListener("input", () => { $("#btn-del-chat-exec").disabled = true; });
  $("#del-chat-include-l2")?.addEventListener("change", () => { $("#btn-del-chat-exec").disabled = true; });
  $("#del-chat-include-vaults")?.addEventListener("change", () => { $("#btn-del-chat-exec").disabled = true; });

  // Full Memory Wipe (preserving chat logins)
  $("#btn-goto-bridge-logins").addEventListener("click", () => { switchTab("system", "cleanup"); switchCleanupSubtab("logins"); });
  $("#btn-wipe-preview").addEventListener("click", () => runWipeAll(true).catch((e) => showToast(e.message, true)));
  $("#wipe-confirm-phrase").addEventListener("input", () => {
    $("#btn-wipe-exec").disabled = $("#wipe-confirm-phrase").value.trim().toUpperCase() !== "USUN";
  });
  $("#btn-wipe-exec").addEventListener("click", () => {
    if (!confirm("UWAGA: Trwale usunąć CAŁĄ pamięć Alfreda (L1, L2, L3, KG, czaty, Redis)? Loginy aplikacji czatowych pozostaną zachowane.")) return;
    runWipeAll(false).catch((e) => showToast(e.message, true));
  });

  // Factory Reset — Wipe EVERYTHING across ALL databases (alfred, synapse, mautrix_*, Redis, Signal)
  $("#btn-nuke-preview")?.addEventListener("click", () => runWipeAllDatabases(true).catch((e) => showToast(e.message, true)));
  $("#nuke-confirm-phrase")?.addEventListener("input", updateNukeButtonState);
  ["#nuke-alfred-db", "#nuke-bridges-db", "#nuke-redis", "#nuke-signal", "#nuke-biometrics", "#nuke-reset-persons"].forEach((sel) => {
    $(sel)?.addEventListener("change", updateNukeButtonState);
  });
  $("#btn-nuke-exec")?.addEventListener("click", () => {
    if (!confirm("OSTATNIE OSTRZEŻENIE: Trwale usunąć WSZYSTKO ze wszystkich zaznaczonych baz danych (PostgreSQL alfred / synapse / mautrix_whatsapp / mautrix_meta, Redis, Signal, sejfy)? Tej operacji NIE DA SIĘ cofnąć!")) return;
    runWipeAllDatabases(false).catch((e) => {
      $("#nuke-result").innerHTML = `<div class="alert alert-err">Błąd Factory Reset: ${esc(e.message)}</div>`;
      showToast(`Błąd Factory Reset: ${e.message}`, true);
      updateNukeButtonState();
    });
  });

  // Pairing Modal controls
  $("#btn-pair-close")?.addEventListener("click", closePairModal);
  $("#pair-modal")?.addEventListener("click", (e) => {
    if (e.target === $("#pair-modal")) closePairModal();
  });
  $("#btn-pair-regen")?.addEventListener("click", () => {
    if (pairModalState) {
      if (pairModalState.platform === "whatsapp") pairModalState.mode = "qr";
      $("#pair-modal-reply-wrap")?.classList.toggle("hidden", pairModalState.platform !== "messenger");
      startPairModalFlow().catch((e) => showToast(e.message, true));
    }
  });
  $("#btn-pair-phone")?.addEventListener("click", () => {
    if (pairModalState && pairModalState.platform === "whatsapp") {
      pairModalState.mode = "phone";
      $("#pair-modal-reply-wrap")?.classList.remove("hidden");
      $("#pair-modal-reply-lbl").textContent = "Wpisz numer telefonu (+48...) i wyślij do @whatsappbot:";
      $("#pair-modal-reply-input").value = "";
      $("#pair-modal-reply-input").rows = 2;
      startPairModalFlow().catch((e) => showToast(e.message, true));
    }
  });
  $("#btn-pair-cancel-flow")?.addEventListener("click", async () => {
    if (pairModalState && pairModalState.platform !== "signal") {
      await triggerMatrixAction(pairModalState.platform, "cancel");
    }
    closePairModal();
  });
  $("#btn-pair-send-reply")?.addEventListener("click", async () => {
    if (!pairModalState || pairModalState.platform === "signal") return;
    const val = ($("#pair-modal-reply-input")?.value || "").trim();
    if (!val) return;
    $("#pair-modal-reply-input").value = "";
    await triggerMatrixAction(pairModalState.platform, "reply", val);
  });
  $("#btn-pair-poll-now")?.addEventListener("click", () => {
    if (pairModalState && pairModalState.platform !== "signal") {
      pollMatrixBridge(pairModalState.platform);
    }
  });

  // Lineage Modal close handlers
  $("#btn-lineage-close")?.addEventListener("click", closeLineageModal);
  $("#lineage-modal")?.addEventListener("click", (e) => {
    if (e.target === $("#lineage-modal")) closeLineageModal();
  });

  // Reclassification Modal controls
  $("#btn-recl-close")?.addEventListener("click", closeReclassifyModal);
  $("#btn-recl-cancel")?.addEventListener("click", closeReclassifyModal);
  $("#reclassify-modal")?.addEventListener("click", (e) => {
    if (e.target === $("#reclassify-modal")) closeReclassifyModal();
  });
  ["#recl-scope", "#recl-cascade"].forEach((sel) => {
    $(sel)?.addEventListener("change", () => {
      if (sel === "#recl-scope" && reclState) reclState.selectedPreset = null;
      refreshReclassifyPreview();
    });
  });
  $$(".recl-flag").forEach((cb) => cb.addEventListener("change", () => {
    if (reclState) reclState.selectedPreset = null;
    refreshReclassifyPreview();
  }));
  ["#recl-hidden-from", "#recl-known-to"].forEach((sel) => {
    $(sel)?.addEventListener("change", () => refreshReclassifyPreview());
  });
  $("#btn-recl-apply")?.addEventListener("click", async () => {
    const payload = getReclPayload(false);
    if (!payload) return;
    const btn = $("#btn-recl-apply");
    btn.disabled = true;
    try {
      const res = await apiJson("/api/memory/reclassify", { method: "POST", body: JSON.stringify(payload) });
      const c = res.counts || {};
      showToast(`Przekwalifikowano → ${res.target?.label || payload.scope} (L3:${c.l3}, L2:${c.l2}, L1:${c.l1}, czaty:${c.messages}, KG:${(c.kg_entities || 0) + (c.kg_relations || 0)})`);
      const wasLayer = reclState?.layer;
      closeReclassifyModal();
      if (wasLayer === "kg_entity" || wasLayer === "kg_relation" || (activeTab === "memory" && activeSubtabs.memory === "kg")) {
        await loadKG();
      }
      if (activeTab === "memory") {
        await loadMemory();
      }
    } catch (err) {
      showToast(`Błąd przekwalifikowania: ${err.message}`, true);
    } finally {
      btn.disabled = false;
    }
  });

  // Knowledge Graph Interactive Explorer & CRUD (search click handled by kgMainSearchBar)
  $("#btn-kg-flyto")?.addEventListener("click", () => {
    const q = ($("#kg-filter-q").value || "").trim().toLowerCase();
    const exp = ensureKgExplorer();
    if (!exp || !exp.nodes.length) return;
    const hit = q
      ? exp.nodes.find((n) => n.name.toLowerCase().includes(q) || (n.aliases || []).some((a) => a.toLowerCase().includes(q)))
      : [...exp.nodes].sort((a, b) => b.degree - a.degree)[0];
    if (hit) exp.flyToNode(hit.id);
    else showToast("Nie znaleziono pasującego węzła na grafie", true);
  });
  $("#kg-layout")?.addEventListener("change", () => {
    const exp = ensureKgExplorer();
    if (!exp) return;
    const mode = $("#kg-layout").value;
    exp.setSetting("layout", mode);
    $("#btn-kg-physics")?.classList.toggle("active", exp.settings.physics);
  });
  $("#kg-label-mode")?.addEventListener("change", () => {
    ensureKgExplorer()?.setSetting("labelMode", $("#kg-label-mode").value);
  });
  $("#kg-lod-mode")?.addEventListener("change", () => {
    const v = $("#kg-lod-mode").value;
    ensureKgExplorer()?.setSetting("lodOverride", v === "auto" ? "auto" : Number(v));
  });
  $("#kg-color-mode")?.addEventListener("change", () => {
    const exp = ensureKgExplorer();
    if (!exp) return;
    exp.setSetting("colorMode", $("#kg-color-mode").value);
    renderKgLegend();
  });
  $("#kg-hop-depth")?.addEventListener("change", () => {
    ensureKgExplorer()?.setSetting("hopDepth", Number($("#kg-hop-depth").value || 1));
  });
  $("#kg-hide-orphans")?.addEventListener("change", () => {
    ensureKgExplorer()?.setSetting("hideOrphans", $("#kg-hide-orphans").checked);
  });
  $("#kg-repulsion")?.addEventListener("input", () => {
    ensureKgExplorer()?.setSetting("repulsion", Number($("#kg-repulsion").value || 5600));
  });
  $("#kg-link-dist")?.addEventListener("input", () => {
    ensureKgExplorer()?.setSetting("linkDist", Number($("#kg-link-dist").value || 150));
  });
  $("#btn-kg-zoom-in")?.addEventListener("click", () => ensureKgExplorer()?.zoomByCenter(1.28));
  $("#btn-kg-zoom-out")?.addEventListener("click", () => ensureKgExplorer()?.zoomByCenter(0.78));
  $("#btn-kg-fit")?.addEventListener("click", () => ensureKgExplorer()?.fitToView(true));
  $("#btn-kg-physics")?.addEventListener("click", () => {
    const exp = ensureKgExplorer();
    if (!exp) return;
    const next = !exp.settings.physics;
    exp.setSetting("physics", next);
    const btn = $("#btn-kg-physics");
    btn.classList.toggle("active", next);
    btn.textContent = next ? "▶" : "⏸";
  });
  $("#btn-kg-minimap")?.addEventListener("click", () => {
    const exp = ensureKgExplorer();
    if (!exp) return;
    const next = !exp.settings.showMinimap;
    exp.setSetting("showMinimap", next);
    $("#btn-kg-minimap")?.classList.toggle("active", next);
  });
  $("#btn-kg-unpin")?.addEventListener("click", () => {
    ensureKgExplorer()?.unpinAll();
    showToast("Odpięto wszystkie przypięte węzły");
  });
  $("#btn-kg-fullscreen")?.addEventListener("click", () => {
    const card = $("#kg-card") || $("#kg-workspace");
    if (!card) return;
    if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
    else card.requestFullscreen?.().catch(() => {});
  });
  document.addEventListener("fullscreenchange", () => {
    setTimeout(() => kgExplorer?.resize(), 80);
  });
  // Live jump-to-node autocomplete dropdown on #kg-filter-q (debounced)
  $("#kg-filter-q").addEventListener("input", _debounce(() => {
    const dd = $("#kg-jump-dropdown");
    if (!dd || !kgExplorer) return;
    const q = ($("#kg-filter-q").value || "").trim().toLowerCase();
    if (!q) { dd.classList.add("hidden"); return; }
    const hits = kgExplorer.nodes
      .filter((n) => n.name.toLowerCase().includes(q) || (n.aliases || []).some((a) => a.toLowerCase().includes(q)))
      .sort((a, b) => b.degree - a.degree)
      .slice(0, 8);
    if (!hits.length) { dd.classList.add("hidden"); return; }
    dd.innerHTML = hits.map((n) => {
      const col = KG_COLORS[n.kind] || "#94a3b8";
      return `<button type="button" class="kg-jump-item" data-kg-flyto-node="${esc(n.id)}">
        <span><span class="kg-legend-dot" style="background:${col};margin-right:6px"></span><strong>${esc(n.name)}</strong></span>
        <span class="muted-note">${esc(n.kind)} · ${n.degree}</span>
      </button>`;
    }).join("");
    dd.classList.remove("hidden");
  }, 130));
  document.addEventListener("click", (e) => {
    if (!e.target.closest?.(".kg-search-wrap")) $("#kg-jump-dropdown")?.classList.add("hidden");
    const insideDd = e.target.closest?.("details.archive-dd");
    $$("details.archive-dd[open]").forEach((d) => {
      if (d !== insideDd) d.open = false;
    });
  });
  $("#btn-kg-export-png")?.addEventListener("click", () => {
    const exp = ensureKgExplorer();
    if (!exp) return;
    const a = document.createElement("a");
    a.href = exp.exportPngDataUrl();
    a.download = `alfred-knowledge-graph-${new Date().toISOString().slice(0, 10)}.png`;
    a.click();
  });
  const kgMainSearchBar = _wireSearch({
    controls: ["#kg-filter-kind", "#kg-include-vaults", "#kg-filter-q"],
    button: "#btn-kg-search",
    target: ["#kg-workspace", "#kg-entities-tbody"],
    label: "⏳ Przeładowywanie Grafu…",
    onSearch: () => loadKG().catch((e) => showToast(e.message, true)),
  });
  $("#btn-kg-reset").addEventListener("click", () => {
    $("#kg-filter-q").value = "";
    $("#kg-filter-kind").value = "";
    kgMainSearchBar.clearDirty();
    if (window.AlfredListKit?.syncAllMultiFilters) window.AlfredListKit.syncAllMultiFilters();
    if (kgExplorer) {
      kgExplorer.settings.hiddenKinds.clear();
      renderKgLegend();
    }
    loadKG().catch((e) => showToast(e.message, true));
  });
  $("#btn-kg-entity-new").addEventListener("click", () => {
    switchKgSubtab("entities");
    const dr = $("#kg-entity-form-drawer");
    if (dr) dr.open = true;
    resetKgEntityForm();
    $("#kg-entity-name").scrollIntoView({ behavior: "smooth", block: "center" });
    $("#kg-entity-name").focus();
  });
  $("#btn-kg-entity-cancel").addEventListener("click", resetKgEntityForm);
  $("#kg-entity-form").addEventListener("submit", (e) => saveKgEntity(e).catch((err) => showToast(err.message, true)));
  $("#btn-kg-rel-new").addEventListener("click", () => {
    switchKgSubtab("relations");
    const dr = $("#kg-rel-form-drawer");
    if (dr) dr.open = true;
    resetKgRelForm();
    $("#kg-rel-subject").scrollIntoView({ behavior: "smooth", block: "center" });
    $("#kg-rel-subject").focus();
  });
  $("#btn-kg-rel-cancel").addEventListener("click", resetKgRelForm);
  $("#kg-rel-form").addEventListener("submit", (e) => saveKgRelation(e).catch((err) => showToast(err.message, true)));

  // Separate Chat App Logins Purge
  $("#purge-logins-phrase").addEventListener("input", () => {
    $("#btn-purge-logins").disabled = $("#purge-logins-phrase").value.trim().toUpperCase() !== "WYLOGUJ";
  });
  $("#btn-purge-logins").addEventListener("click", () => {
    if (!confirm("Wylogować wybrane aplikacje czatowe (WhatsApp / Messenger / Signal)? Pamięć Alfreda pozostanie nienaruszona.")) return;
    runPurgeBridgeLogins().catch((e) => showToast(e.message, true));
  });

  // Bridges & Per-Chat Scope Manager & Backfill Config
  $("#btn-bridges-backfill").addEventListener("click", () => runBridgesBackfill().catch((e) => showToast(e.message, true)));

  // Per-Chat Selective Backfill filters & triggers
  $("#btn-bf-sel-refresh")?.addEventListener("click", () =>
    loadBackfillChatsCatalog(true).then(() => showToast("Odświeżono listę czatów z komunikatorów")).catch((e) => showToast(e.message, true))
  );
  const bfSelSearchBar = _wireSearch({
    controls: ["#bf-sel-type", "#bf-sel-owner", "#bf-sel-group", "#bf-sel-person", "#bf-sel-q", "#bf-sel-hide-ignored"],
    button: "#btn-bf-sel-search",
    target: "#bf-sel-tbody",
    label: "⏳ Filtrowanie czatów…",
    onSearch: () => renderBackfillChatsTable(),
  });
  $("#bf-sel-platform-pills")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-bf-plat]");
    if (!btn) return;
    backfillSelPlatform = btn.getAttribute("data-bf-plat") || "";
    populateBackfillGroupAndPersonSelects();
    bfSelSearchBar.clearDirty();
    if (window.AlfredListKit?.withLoading) {
      window.AlfredListKit.withLoading("#bf-sel-tbody", () => renderBackfillChatsTable(), { buttons: [btn], isChip: true, label: "⏳ Filtrowanie…", minMs: 140 });
    } else {
      renderBackfillChatsTable();
    }
  });
  $("#bf-sel-type")?.addEventListener("change", () => {
    const tv = $("#bf-sel-type").value;
    if (tv === "dm" && $("#bf-sel-group")) $("#bf-sel-group").value = "";
    if (tv === "group" && $("#bf-sel-person")) $("#bf-sel-person").value = "";
    populateBackfillGroupAndPersonSelects();
  });
  $("#bf-sel-owner")?.addEventListener("change", () => {
    populateBackfillGroupAndPersonSelects();
  });
  $("#bf-sel-group")?.addEventListener("change", () => {
    if ($("#bf-sel-group").value) {
      if ($("#bf-sel-person")) $("#bf-sel-person").value = "";
      if ($("#bf-sel-type") && $("#bf-sel-type").value === "dm") $("#bf-sel-type").value = "group";
    }
  });
  $("#bf-sel-person")?.addEventListener("change", () => {
    if ($("#bf-sel-person").value) {
      if ($("#bf-sel-group")) $("#bf-sel-group").value = "";
      if ($("#bf-sel-type") && $("#bf-sel-type").value === "group") $("#bf-sel-type").value = "dm";
    }
  });
  $("#bf-sel-chk-all")?.addEventListener("change", (e) => {
    const on = !!e.target.checked;
    for (const c of backfillCatalogFiltered) {
      const k = bfChatKey(c);
      const rowEl = document.querySelector(`.bf-sel-chk[value="${CSS.escape(k)}"]`)?.closest("tr");
      if (rowEl && rowEl.classList.contains("uni-row-hidden")) continue;
      if (on) backfillSelectedKeys.add(k);
      else backfillSelectedKeys.delete(k);
    }
    $$(".bf-sel-chk").forEach((el) => {
      const tr = el.closest("tr");
      if (tr && tr.classList.contains("uni-row-hidden")) return;
      el.checked = on;
      el.dispatchEvent(new Event("change", { bubbles: true }));
    });
    updateBackfillSelBatchBtn();
  });
  $("#bf-sel-tbody")?.addEventListener("change", (e) => {
    const chk = e.target.closest(".bf-sel-chk");
    if (!chk) return;
    if (chk.checked) backfillSelectedKeys.add(chk.value);
    else backfillSelectedKeys.delete(chk.value);
    const chkAll = $("#bf-sel-chk-all");
    if (chkAll) {
      chkAll.checked = backfillCatalogFiltered.length > 0 && backfillCatalogFiltered.every((c) => backfillSelectedKeys.has(bfChatKey(c)));
    }
    updateBackfillSelBatchBtn();
  });
  $("#bf-sel-tbody")?.addEventListener("click", (e) => {
    const ignBtn = e.target.closest("[data-bf-ignore-key]");
    if (ignBtn) {
      const key = ignBtn.getAttribute("data-bf-ignore-key");
      const target = (backfillCatalogAll || []).find((c) => bfChatKey(c) === key);
      if (target) openIgnoreChatModal(target, { purgeOnly: false });
      return;
    }
    const btn = e.target.closest("[data-bf-single-key]");
    if (!btn) return;
    const key = btn.getAttribute("data-bf-single-key");
    const target = (backfillCatalogAll || []).find((c) => bfChatKey(c) === key);
    if (!target) return;
    runSelectiveBackfill([target]).catch((err) => showToast(err.message, true));
  });
  $("#btn-bf-sel-run-selected")?.addEventListener("click", () => {
    const selected = (backfillCatalogAll || []).filter((c) => !c.ignored && backfillSelectedKeys.has(bfChatKey(c)));
    if (!selected.length) {
      showToast("Brak nieignorowanych czatów wśród zaznaczonych", true);
      return;
    }
    runSelectiveBackfill(selected).catch((err) => showToast(err.message, true));
  });
  $("#btn-bf-save-default")?.addEventListener("click", async () => {
    const days = Number($("#bf-days")?.value ?? 90);
    const btn = $("#btn-bf-save-default");
    btn.disabled = true;
    try {
      const r = await apiJson("/api/bridges/backfill-config", {
        method: "POST",
        body: JSON.stringify({ bridge: "all", days }),
      });
      const dStr = String(days);
      ["#bf-sel-days", "#wa-pair-backfill-days", "#fb-pair-backfill-days"].forEach((sel) => {
        const el = $(sel);
        if (el && Array.from(el.options).some((o) => o.value === dStr)) el.value = dStr;
      });
      $("#bridges-backfill-result").innerHTML = `<div class="alert alert-ok">
        Zapisano domyślną długość backfillu: <strong>${days === 0 ? "pełna historia" : days + " dni"}</strong> i zastosowano w konfiguracji mostków.
      </div>`;
      showToast(`Zapisano długość backfillu: ${days === 0 ? "pełna" : days + " dni"}`);
    } catch (err) {
      showToast(`Błąd zapisu długości backfillu: ${err.message}`, true);
    } finally {
      btn.disabled = false;
    }
  });
  $("#btn-bridges-compress").addEventListener("click", () => runBridgesCompress().catch((e) => showToast(e.message, true)));
  if ($("#btn-deduplicate-bridges")) {
    $("#btn-deduplicate-bridges").addEventListener("click", async () => {
      const btn = $("#btn-deduplicate-bridges");
      btn.disabled = true;
      try {
        const res = await apiJson("/api/bridges/deduplicate", { method: "POST", body: "{}" });
        const merged = (res.duplicates_merged_remote_id ?? 0) + (res.duplicates_merged_content_hash ?? 0);
        $("#chat-scopes-result").innerHTML = `<div class="alert alert-ok">
          Sprawdzono <strong>${res.checked ?? 0}</strong> wiadomości: uzupełniono kanoniczne ID: <strong>${res.identities_backfilled ?? 0}</strong> • scalono duplikatów: <strong>${merged}</strong> (ID: ${res.duplicates_merged_remote_id ?? 0}, treść: ${res.duplicates_merged_content_hash ?? 0}) • awansowano czatów do 🏠 HOUSEHOLD: <strong>${res.chats_promoted_household ?? 0}</strong>.
        </div>`;
        showToast(`Deduplikacja zakończona: scalono ${merged} duplikatów`);
        await loadBridgesTab();
      } catch (err) {
        showToast(`Błąd deduplikacji: ${err.message}`, true);
      } finally {
        btn.disabled = false;
      }
    });
  }
  if ($("#btn-reclassify-scopes")) {
    $("#btn-reclassify-scopes").addEventListener("click", async () => {
      const btn = $("#btn-reclassify-scopes");
      btn.disabled = true;
      try {
        const res = await apiJson("/api/bridges/reclassify-scopes", { method: "POST", body: "{}" });
        $("#chat-scopes-result").innerHTML = `<div class="alert alert-ok">
          Przeklasyfikowano <strong>${res.chats_total ?? 0}</strong> czatów: 🏠 wspólnych HOUSEHOLD: <strong>${res.household_chats ?? 0}</strong> • 🔐 w sejfach osobistych: <strong>${res.vault_chats ?? 0}</strong> • zaktualizowano wiadomości: ${res.messages_updated ?? 0}, wątków L2: ${res.l2_updated ?? 0}, faktów L3: ${res.l3_updated ?? 0}.
        </div>`;
        showToast(`Przeklasyfikowano czaty: ${res.household_chats ?? 0} HOUSEHOLD, ${res.vault_chats ?? 0} Sejfy`);
        await loadBridgesTab();
      } catch (err) {
        showToast(`Błąd przeklasyfikowania: ${err.message}`, true);
      } finally {
        btn.disabled = false;
      }
    });
  }
  _wireSearch({
    controls: ["#chat-scopes-filter", "#chat-scopes-platform-filter", "#chat-scopes-owner-filter", "#chat-scopes-scope-filter", "#chat-scopes-type-filter"],
    button: "#btn-chat-scopes-search",
    target: "#chat-scopes-tbody",
    label: "⏳ Filtrowanie zakresów…",
    onSearch: renderBridgeChatScopesTable,
  });
  _wireSearch({
    controls: ["#ignored-plat-filter", "#ignored-type-filter", "#ignored-q-filter"],
    button: "#btn-ignored-search",
    target: "#ignored-chats-tbody",
    label: "⏳ Filtrowanie ignorowanych…",
    onSearch: renderIgnoredChatsTable,
  });
  $("#btn-ignored-goto-catalog")?.addEventListener("click", () => switchSectionSubtab("bridges", "backfill"));
  $("#btn-ign-modal-close")?.addEventListener("click", closeIgnoreChatModal);
  $("#btn-ign-modal-cancel")?.addEventListener("click", closeIgnoreChatModal);
  $("#ignore-chat-modal")?.addEventListener("click", (e) => {
    if (e.target === $("#ignore-chat-modal")) closeIgnoreChatModal();
  });
  $("#ign-modal-del-db")?.addEventListener("change", updateIgnoreModalBtnLabel);
  $("#ign-modal-del-mem")?.addEventListener("change", updateIgnoreModalBtnLabel);
  $("#btn-ign-modal-confirm")?.addEventListener("click", () => submitIgnoreChatModal());
  document.body.addEventListener("click", (e) => {
    const ignScopeBtn = e.target.closest("[data-ignore-scope-id]");
    if (ignScopeBtn) {
      const plat = ignScopeBtn.dataset.ignoreScopePlat;
      const cid = ignScopeBtn.dataset.ignoreScopeId;
      const item = (bridgeChatsCache || []).find((x) => x.platform === plat && x.chat_id === cid) || { platform: plat, chat_id: cid, chat_name: cid };
      openIgnoreChatModal(item, { purgeOnly: false });
      return;
    }
    const purgeIgnBtn = e.target.closest("[data-ign-purge-id]");
    if (purgeIgnBtn) {
      const plat = purgeIgnBtn.dataset.ignPurgePlat;
      const cid = purgeIgnBtn.dataset.ignPurgeId;
      const item = (bridgeIgnoredCache || []).find((x) => x.platform === plat && x.chat_id === cid) || { platform: plat, chat_id: cid, chat_name: cid };
      openIgnoreChatModal(item, { purgeOnly: true });
      return;
    }
    const unignBtn = e.target.closest("[data-unignore-id]");
    if (unignBtn) {
      unignoreChatAction(unignBtn.dataset.unignorePlat, unignBtn.dataset.unignoreId, unignBtn.dataset.unignoreName);
    }
  });
  document.body.addEventListener("change", async (e) => {
    const sel = e.target;
    if (sel && sel.dataset && sel.dataset.chatScopeId) {
      const plat = sel.dataset.chatScopePlat;
      const cid = sel.dataset.chatScopeId;
      const newScope = sel.value;
      try {
        const r = await apiJson("/api/bridges/chat-scope", {
          method: "POST",
          body: JSON.stringify({ platform: plat, chat_id: cid, scope: newScope }),
        });
        sel.classList.toggle("is-vault", newScope.startsWith("PRIVATE:"));
        sel.classList.toggle("is-household", newScope === "HOUSEHOLD");
        showToast(`Zmieniono zakres czatu na ${newScope} (wiad.: ${r.messages_updated}, L2: ${r.l2_updated}, L3: ${r.l3_updated})`);
        const item = bridgeChatsCache.find((x) => x.platform === plat && x.chat_id === cid);
        if (item) { item.scope = newScope; item.has_override = true; }
      } catch (err) {
        showToast(`Błąd zmiany zakresu: ${err.message}`, true);
        await loadBridgesTab();
      }
    }
  });
  $("#wa-import-form").addEventListener("submit", (e) => runWhatsAppImport(e).catch((err) => showToast(err.message, true)));
  $("#fb-import-form")?.addEventListener("submit", (e) => runMessengerImport(e).catch((err) => showToast(err.message, true)));
  $("#btn-fb-preview")?.addEventListener("click", () => previewChatImportFile("messenger").catch((err) => showToast(err.message, true)));
  $("#btn-wa-preview")?.addEventListener("click", () => previewChatImportFile("whatsapp").catch((err) => showToast(err.message, true)));
  $("#fb-import-file")?.addEventListener("change", () => {
    if ($("#fb-import-file")?.files?.length) previewChatImportFile("messenger").catch((err) => showToast(err.message, true));
  });
  $("#wa-import-file")?.addEventListener("change", () => {
    if ($("#wa-import-file")?.files?.length) previewChatImportFile("whatsapp").catch((err) => showToast(err.message, true));
  });
  // Keep global date-range preset and custom Od/Do inputs cleanly synchronized
  for (const pfx of ["fb", "wa"]) {
    $(`#${pfx}-import-days`)?.addEventListener("change", () => {
      if ($(`#${pfx}-import-date-from`)) $(`#${pfx}-import-date-from`).value = "";
      if ($(`#${pfx}-import-date-to`)) $(`#${pfx}-import-date-to`).value = "";
    });
  }
  // Delegated interactions inside staged chat pickers (Messenger & WhatsApp)
  for (const boxId of ["#fb-import-preview", "#wa-import-preview"]) {
    $(boxId)?.addEventListener("change", (e) => {
      const t = e.target;
      if (!t) return;
      const plat = t.dataset?.plat;
      const st = plat ? stagedFileImports[plat] : null;
      if (!st) return;
      if (t.classList.contains("staged-chat-cb")) {
        const ck = t.dataset.ckey;
        if (t.checked) st.selectedKeys.add(ck);
        else st.selectedKeys.delete(ck);
        const tr = t.closest("tr");
        if (tr) tr.style.opacity = t.checked ? "" : ".6";
        _updateStagedImportButton(plat);
      } else if (t.classList.contains("staged-filter-type")) {
        st.filterType = t.value || "all";
        renderStagedChatPicker(plat);
      } else if (t.classList.contains("staged-chat-df") || t.classList.contains("staged-chat-dt")) {
        const ck = t.dataset.ckey;
        st.perChatDates[ck] = st.perChatDates[ck] || { date_from: "", date_to: "" };
        if (t.classList.contains("staged-chat-df")) st.perChatDates[ck].date_from = t.value || "";
        else st.perChatDates[ck].date_to = t.value || "";
      } else if (t.classList.contains("staged-chat-target")) {
        const ck = t.dataset.ckey;
        const val = String(t.value || "auto");
        st.perChatTargets = st.perChatTargets || {};
        if (val === "auto") {
          delete st.perChatTargets[ck];
        } else if (val.startsWith("existing:")) {
          const canon = val.slice("existing:".length);
          const hit = (st.existing_chats || []).find((ec) => (ec.canonical_chat_id || ec.chat_id) === canon);
          st.perChatTargets[ck] = hit
            ? {
                mode: "existing",
                canonical_chat_id: hit.canonical_chat_id || hit.chat_id,
                chat_id: hit.room_id || hit.chat_id,
                room_id: hit.room_id || "",
                chat_name: hit.chat_name || "",
                is_group: !!hit.is_group,
                scope: hit.scope || "HOUSEHOLD",
                person_ids: [],
              }
            : { mode: "existing", canonical_chat_id: canon, person_ids: [] };
        } else if (val.startsWith("person:")) {
          const pid = val.slice("person:".length);
          st.perChatTargets[ck] = { mode: "person", person_ids: [pid], chat_name: "" };
        } else if (val === "persons_multi") {
          const prev = st.perChatTargets[ck] || {};
          st.perChatTargets[ck] = { mode: "persons", person_ids: Array.isArray(prev.person_ids) ? prev.person_ids : [], chat_name: prev.chat_name || "" };
        }
        renderStagedChatPicker(plat);
      } else if (t.classList.contains("staged-chat-person-cb")) {
        const ck = t.dataset.ckey;
        st.perChatTargets = st.perChatTargets || {};
        const cur = st.perChatTargets[ck] || { mode: "persons", person_ids: [], chat_name: "" };
        const set = new Set(cur.person_ids || []);
        if (t.checked) set.add(t.value);
        else set.delete(t.value);
        cur.mode = "persons";
        cur.person_ids = Array.from(set);
        st.perChatTargets[ck] = cur;
      }
    });
    $(boxId)?.addEventListener("input", (e) => {
      const t = e.target;
      if (t?.classList?.contains("staged-chat-custom-name")) {
        const plat = t.dataset.plat;
        const ck = t.dataset.ckey;
        const st = stagedFileImports[plat];
        if (st && st.perChatTargets?.[ck]) {
          st.perChatTargets[ck].chat_name = t.value || "";
        }
        return;
      }
      if (t?.classList?.contains("staged-filter-q")) {
        const plat = t.dataset.plat;
        const st = stagedFileImports[plat];
        if (!st) return;
        st.filterQ = t.value || "";
        const pos = t.selectionStart;
        renderStagedChatPicker(plat);
        const inp2 = $(boxId)?.querySelector(".staged-filter-q");
        if (inp2) { inp2.focus(); try { inp2.setSelectionRange(pos, pos); } catch {} }
      }
    });
    $(boxId)?.addEventListener("click", (e) => {
      const disc = e.target?.closest?.("[data-staged-discard]");
      if (disc) {
        const plat = disc.dataset.stagedDiscard;
        const pfx = _importUiPrefix(plat);
        const sid = stagedFileImports[plat]?.staging_id;
        stagedFileImports[plat] = null;
        if ($(`#${pfx}-import-file`)) $(`#${pfx}-import-file`).value = "";
        renderStagedChatPicker(plat);
        if (sid) {
          apiJson("/api/bridges/import-staged/discard", { method: "POST", body: JSON.stringify({ staging_id: sid }) }).catch(() => {});
        }
        return;
      }
      const selBtn = e.target?.closest?.("[data-staged-sel]");
      if (selBtn) {
        const plat = selBtn.dataset.plat;
        const mode = selBtn.dataset.stagedSel;
        const st = stagedFileImports[plat];
        if (!st) return;
        if (mode === "none") {
          st.selectedKeys.clear();
        } else if (mode === "household") {
          st.selectedKeys = new Set((st.chats || []).filter((c) => c.auto_scope === "HOUSEHOLD" && !c.ignored).map((c) => c.chat_key));
        } else if (mode === "all") {
          const q = (st.filterQ || "").trim().toLowerCase();
          const ft = st.filterType || "all";
          for (const c of (st.chats || [])) {
            if (ft === "group" && !c.is_group) continue;
            if (ft === "dm" && c.is_group) continue;
            if (q && !`${c.title || ""} ${(c.participants || []).join(" ")} ${c.auto_scope || ""}`.toLowerCase().includes(q)) continue;
            st.selectedKeys.add(c.chat_key);
          }
        }
        renderStagedChatPicker(plat);
      }
    });
  }
  $("#wa-user").addEventListener("change", () => pollMatrixBridge("whatsapp"));
  $("#fb-user").addEventListener("change", () => pollMatrixBridge("messenger"));
  $("#btn-wa-reply").addEventListener("click", async () => {
    const val = $("#wa-reply-input").value.trim();
    if (!val) return;
    $("#wa-reply-input").value = "";
    await triggerMatrixAction("whatsapp", "reply", val);
  });
  $("#btn-fb-reply").addEventListener("click", async () => {
    const val = $("#fb-reply-input").value.trim();
    if (!val) return;
    $("#fb-reply-input").value = "";
    await triggerMatrixAction("messenger", "reply", val);
  });
  $("#btn-fb-poll").addEventListener("click", () => pollMatrixBridge("messenger"));
  $("#btn-signal-refresh").addEventListener("click", () => loadBridgesTab().catch((e) => showToast(e.message, true)));
  $("#btn-sig-groups-refresh")?.addEventListener("click", async () => {
    try {
      const ov = await apiJson("/api/bridges/signal/chat-config?refresh=1");
      renderSignalChatPanel(ov);
      showToast(`Odświeżono grupy Signal (${(ov.groups || []).length})`);
    } catch (e) {
      showToast(e.message, true);
    }
  });
  $("#btn-sig-cfg-save")?.addEventListener("click", async () => {
    try {
      const r = await apiJson("/api/bridges/signal/chat-config", {
        method: "POST",
        body: JSON.stringify({
          enabled: !!$("#sig-cfg-enabled")?.checked,
          note_to_self_enabled: !!$("#sig-cfg-nts")?.checked,
          dm_mention_enabled: !!$("#sig-cfg-dm-mention")?.checked,
          archive_incoming: !!$("#sig-cfg-archive")?.checked,
          edit_in_place_enabled: !!$("#sig-cfg-edit-in-place")?.checked,
          sync_shopping_board_enabled: !!$("#sig-cfg-sync-shopping")?.checked,
          household_group_id: $("#sig-cfg-household-group")?.value ?? "",
        }),
      });
      if (r.overview) renderSignalChatPanel(r.overview);
      showToast("💾 Zapisano ustawienia rozmów Signal (aktywne natychmiast)");
    } catch (e) {
      showToast(e.message, true);
    }
  });
  $("#sig-cfg-household-group")?.addEventListener("change", async (e) => {
    try {
      const gid = e.target.value || "";
      const r = await apiJson("/api/bridges/signal/chat-config", {
        method: "POST",
        body: JSON.stringify({ household_group_id: gid }),
      });
      if (r.overview) renderSignalChatPanel(r.overview);
      showToast(gid ? "🏠 Zapisano kanał domowy Signal" : "✨ Przywrócono automatyczny wybór kanału domowego Signal");
    } catch (err) {
      showToast(err.message, true);
    }
  });
  $("#signal-groups-tbody")?.addEventListener("change", async (e) => {
    const sel = e.target.closest("[data-sig-group-mode]");
    if (!sel) return;
    const gid = sel.dataset.sigGroupMode;
    const mode = sel.value;
    try {
      const r = await apiJson("/api/bridges/signal/chat-config", {
        method: "POST",
        body: JSON.stringify({ group_modes: { [gid]: mode } }),
      });
      if (r.overview) renderSignalChatPanel(r.overview);
      showToast(`✅ Zapisano tryb grupy Signal: ${mode}`);
    } catch (err) {
      showToast(err.message, true);
    }
  });
  $("#btn-sig-create-group")?.addEventListener("click", async () => {
    const name = ($("#sig-new-grp-name")?.value || "Dom (Alfred)").trim();
    const members = ($("#sig-new-grp-members")?.value || "").trim();
    const mode = $("#sig-new-grp-mode")?.value || "always";
    const box = $("#sig-create-group-result");
    try {
      const r = await apiJson("/api/bridges/signal/groups/create", {
        method: "POST",
        body: JSON.stringify({ name, members, mode }),
      });
      if (r.overview) renderSignalChatPanel(r.overview);
      if (box) box.innerHTML = `<div class="alert alert-ok">✅ Utworzono grupę Signal <strong>„${esc(name)}”</strong> i włączono tryb <code>${esc(mode)}</code>! Możesz już pisać w tej grupie z Alfredem.</div>`;
      showToast(`Utworzono grupę Signal „${name}”`);
    } catch (err) {
      if (box) box.innerHTML = `<div class="alert alert-err">❌ ${esc(err.message)}</div>`;
      showToast(err.message, true);
    }
  });
  $("#btn-signal-test-self")?.addEventListener("click", () => {
    const acc = ($("#signal-test-sender")?.value || signalChatOverviewCache?.account || "").trim();
    if (!acc) { showToast("Brak sparowanego konta Signal", true); return; }
    if ($("#signal-test-to")) $("#signal-test-to").value = acc;
    if ($("#signal-test-msg")) $("#signal-test-msg").value = "Cześć! Test Notatki dla siebie z panelu Alfreda.";
  });
  $("#btn-signal-qr").addEventListener("click", () => {
    const owner = ($("#signal-pair-owner")?.value || "").trim();
    const expPh = owner ? (findPersonInCache(owner)?.phone_number || signalChatOverviewCache?.resident_phones?.[owner] || "") : "";
    openPairModal({ platform: "signal", user: owner, mode: "qr", expectedPhone: expPh }).catch((e) => showToast(e.message, true));
  });
  $("#btn-signal-test").addEventListener("click", async () => {
    try {
      const target = ($("#signal-test-to").value || "").trim();
      const sender = ($("#signal-test-sender")?.value || "").trim();
      const r = await apiJson("/api/bridges/signal/test", {
        method: "POST",
        body: JSON.stringify({ sender, recipient: target, message: $("#signal-test-msg").value, is_group: target.startsWith("group.") }),
      });
      $("#signal-test-result").innerHTML = `<div class="alert alert-ok">✅ Wysłano! <code>${esc(JSON.stringify(r))}</code></div>`;
    } catch (e) {
      $("#signal-test-result").innerHTML = `<div class="alert alert-err">❌ ${esc(e.message)}</div>`;
    }
  });

  // Proactive Alerts, Reminders & Voice/Signal Simulator
  $("#btn-proactive-refresh")?.addEventListener("click", () => loadProactiveTab(true).catch((e) => showToast(e.message, true)));
  $("#pro-upcoming-days")?.addEventListener("change", () => loadProactiveTab(false).catch((e) => showToast(e.message, true)));
  $("#btn-proactive-check-now")?.addEventListener("click", async () => {
    try {
      const r = await apiJson("/api/proactive/check", { method: "POST", body: "{}" });
      showToast(`Skan proaktywny zakończony: wysłano ${r.dispatched_count ?? 0} powiadomień`);
      await loadProactiveTab(false);
    } catch (e) {
      showToast(e.message, true);
    }
  });
  $("#proactive-rem-form")?.addEventListener("submit", (e) => createProactiveReminder(e).catch((err) => showToast(err.message, true)));
  $("#btn-pro-sim-dry")?.addEventListener("click", () => runProactiveSim(true).catch((e) => showToast(e.message, true)));
  $("#btn-pro-sim-send")?.addEventListener("click", () => runProactiveSim(false).catch((e) => showToast(e.message, true)));
  document.addEventListener("click", async (e) => {
    const haBtn = e.target.closest("[data-ha-mode]");
    if (haBtn) {
      try {
        const mode = haBtn.dataset.haMode;
        await apiJson("/api/proactive/house-mode", { method: "POST", body: JSON.stringify({ mode }) });
        showToast(`Ustawiono tryb domu HA: ${mode}`);
        await loadProactiveTab(false);
      } catch (err) {
        showToast(err.message, true);
      }
      return;
    }
    const remBtn = e.target.closest("[data-rem-status]");
    if (remBtn) {
      try {
        const id = Number(remBtn.dataset.remId);
        const action = remBtn.dataset.remStatus;
        await apiJson("/api/proactive/reminders/status", { method: "POST", body: JSON.stringify({ id, action }) });
        showToast(action === "delete" ? "Usunięto przypomnienie" : "Zaktualizowano przypomnienie");
        await loadProactiveTab(false);
      } catch (err) {
        showToast(err.message, true);
      }
    }
  });

  // Config
  $("#btn-save-config").addEventListener("click", () => saveConfig().catch((e) => showToast(e.message, true)));
  $("#btn-test-ha").addEventListener("click", async () => {
    const haUrl = $('.cfg-input[data-key="HA_URL"]')?.value || "";
    const haTok = $('.cfg-input[data-key="HA_TOKEN"]')?.value || "";
    const r = await apiJson("/api/config/test-ha", { method: "POST", body: JSON.stringify({ ha_url: haUrl, ha_token: haTok }) });
    $("#config-status").innerHTML = r.ok
      ? `<div class="alert alert-ok">Połączenie z Home Assistant OK (HTTP ${r.http}): <code>${esc(r.response)}</code></div>`
      : `<div class="alert alert-err">Błąd Home Assistant: ${esc(r.error)}</div>`;
  });
  $("#btn-apply-restart").addEventListener("click", async () => {
    if (!confirm("Zrestartować orchestrator i audio-gateway aby zastosować nowy .env?")) return;
    showToast("Restartuję orchestrator i audio-gateway…");
    await apiJson("/api/docker/restart", { method: "POST", body: JSON.stringify({ service: "orchestrator" }) });
    await apiJson("/api/docker/restart", { method: "POST", body: JSON.stringify({ service: "audio-gateway" }) });
    showToast("Zrestartowano orchestrator i audio-gateway");
  });

  // Sentiment Analysis Tab (Explicit "Zastosuj filtry" for dropdown/date edits; quick source/view/period pills apply immediately!)
  const sentSearchBar = _wireSearch({
    controls: [
      "#sent-days",
      "#sent-date-from",
      "#sent-date-to",
      "#sent-platform",
      "#sent-chat",
      "#sent-speaker",
      "#sent-label",
      "#sent-arc",
      "#sent-override-filter",
      "#sent-sort",
      "#sent-q",
    ],
    buttons: ["#btn-sent-search", "#btn-sent-threads-search"],
    target: ["#sent-items-tbody", ".sent-narrative-card", "#sent-kpi-grid"],
    label: "⏳ Analizowanie sentymentu…",
    onDirtyChange: (dirty) => {
      $("#sent-pending-pill")?.classList.toggle("hidden", !dirty);
    },
    onSearch: () => triggerSentimentFilterUpdate(),
  });

  const triggerSentimentFilterUpdate = (chipBtn = null) => {
    sentSearchBar.clearDirty();
    const runBoth = () =>
      Promise.all([
        runSentimentAsyncSearch({ append: false }),
        loadSentimentTab({ skipSearchReset: true }).catch((err) => showToast(err.message, true)),
      ]);
    if (window.AlfredListKit?.withLoading) {
      return window.AlfredListKit.withLoading([".sent-narrative-card", "#sent-kpi-grid"], runBoth, {
        buttons: chipBtn ? [chipBtn] : [],
        isChip: Boolean(chipBtn),
        label: "⏳ Przeładowywanie analizy…",
        minMs: 180,
      });
    }
    return runBoth();
  };
  $("#sent-sort")?.addEventListener("change", () => {
    sentimentHeaderSortOverride = "";
  });
  $("#sent-items-tbody")?.addEventListener("uni:sortchange", (e) => {
    const d = e.detail || {};
    const colKeys = ["date", "platform", "speaker", "score", "topic"];
    const key = colKeys[Number(d.dataColIndex ?? -1)] || "";
    const nextSort = key && d.dir ? `${key}_${d.dir}` : "";
    sentimentHeaderSortOverride = nextSort;
    const sortSel = $("#sent-sort");
    if (sortSel && nextSort && Array.from(sortSel.options).some((o) => o.value === nextSort)) {
      sortSel.value = nextSort;
    } else if (sortSel && !nextSort) {
      sortSel.value = "date_desc";
    }
    runSentimentAsyncSearch({ append: false });
  });

  $("#sent-cat-pills")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-sent-cat]");
    if (!btn) return;
    const nextCat = btn.getAttribute("data-sent-cat") || "all";
    sentimentActiveCat = nextCat;
    if ($("#sent-chat")) $("#sent-chat").value = "";
    // Prevent contradictory Category + Platform combinations (e.g. Dom L1 + WhatsApp)
    const platEl = $("#sent-platform");
    if (platEl && platEl.value) {
      const pToks = window.AlfredListKit?.splitMultiFilter ? window.AlfredListKit.splitMultiFilter(platEl.value) : [platEl.value];
      const hasVoice = pToks.includes("voice");
      const hasMsg = pToks.some((t) => t !== "voice");
      if (nextCat === "home_voice" && hasMsg) {
        platEl.value = "";
        if (window.AlfredListKit?.syncMultiFilter) window.AlfredListKit.syncMultiFilter("#sent-platform");
      } else if ((nextCat === "residents_dm" || nextCat === "group_chats" || nextCat === "other_dm") && hasVoice && !hasMsg) {
        platEl.value = "";
        if (window.AlfredListKit?.syncMultiFilter) window.AlfredListKit.syncMultiFilter("#sent-platform");
      }
    }
    if (window.AlfredListKit?.syncMultiFilter) window.AlfredListKit.syncMultiFilter("#sent-chat");
    triggerSentimentFilterUpdate(btn);
  });
  $("#sent-view-pills")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-sent-view]");
    if (!btn) return;
    sentimentActiveView = btn.getAttribute("data-sent-view") || "threads";
    triggerSentimentFilterUpdate(btn);
  });
  $("#sent-period-pills")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-sent-period]");
    if (!btn) return;
    const val = btn.getAttribute("data-sent-period") || "90";
    if (val === "custom") {
      sentimentCustomDatesOpen = true;
      syncSentimentPeriodUI();
      const dfEl = $("#sent-date-from");
      const dfVis = dfEl?.closest(".uni-date-wrap")?.querySelector(".uni-date-display");
      (dfVis || dfEl)?.focus();
      return;
    }
    sentimentCustomDatesOpen = false;
    if ($("#sent-days")) $("#sent-days").value = val;
    if ($("#sent-date-from")) $("#sent-date-from").value = "";
    if ($("#sent-date-to")) $("#sent-date-to").value = "";
    syncSentimentPeriodUI();
    triggerSentimentFilterUpdate(btn);
  });
  ["#sent-date-from", "#sent-date-to"].forEach((sel) => {
    $(sel)?.addEventListener("change", () => {
      if (($(sel)?.value || "").trim()) sentimentCustomDatesOpen = true;
      syncSentimentPeriodUI();
    });
  });
  $("#sent-days")?.addEventListener("change", () => {
    sentimentCustomDatesOpen = false;
    if ($("#sent-date-from")) $("#sent-date-from").value = "";
    if ($("#sent-date-to")) $("#sent-date-to").value = "";
    syncSentimentPeriodUI();
  });
  // Interactive 1-click removal on any active filter chip (both in top Scope Bar & Breakdown card headers)
  ["#sent-active-filters", "#sent-speakers-filter-badge", "#sent-chats-filter-badge"].forEach((sel) => {
    $(sel)?.addEventListener("click", (e) => {
      const chipBtn = e.target.closest("[data-sent-clear-filter]");
      if (!chipBtn) return;
      const fKey = chipBtn.getAttribute("data-sent-clear-filter") || "";
      const fVal = chipBtn.getAttribute("data-sent-clear-val") || "";
      if (!fKey) return;
      clearSingleSentimentFilter(fKey, fVal);
      triggerSentimentFilterUpdate();
    });
  });
  $("#btn-sent-reset-filters")?.addEventListener("click", () => {
    sentimentActiveCat = "all";
    sentimentCustomDatesOpen = false;
    if ($("#sent-days")) $("#sent-days").value = "90";
    ["#sent-date-from", "#sent-date-to", "#sent-platform", "#sent-chat", "#sent-speaker", "#sent-label", "#sent-arc", "#sent-override-filter", "#sent-q"].forEach((s) => {
      if ($(s)) $(s).value = "";
    });
    if ($("#sent-sort")) $("#sent-sort").value = "date_desc";
    sentimentHeaderSortOverride = "";
    window.AlfredListKit?.getEnhanced?.("sent-items-tbody")?.sortHandle?.clearSort?.();
    if (window.AlfredListKit?.syncAllMultiFilters) window.AlfredListKit.syncAllMultiFilters();
    syncSentimentPeriodUI();
    triggerSentimentFilterUpdate();
  });
  $("#btn-sent-load-more")?.addEventListener("click", () => {
    runSentimentAsyncSearch({ append: true });
  });
  $("#sent-items-tbody")?.addEventListener("click", (e) => {
    const expBtn = e.target.closest("[data-sent-expand-thread]");
    if (expBtn) {
      const tkey = expBtn.getAttribute("data-sent-expand-thread") || "";
      if (tkey) toggleSentimentThreadTurns(expBtn, tkey).catch((err) => showToast(err.message, true));
      return;
    }
    const qTh = e.target.closest("[data-sent-quick-thread]");
    if (qTh) {
      const tkey = qTh.getAttribute("data-sent-quick-thread") || "";
      const lbl = qTh.getAttribute("data-lbl") || "neutral";
      if (tkey) applyQuickSentimentOverride("thread", tkey, lbl).catch((err) => showToast(err.message, true));
      return;
    }
    const qRec = e.target.closest("[data-sent-quick-record]");
    if (qRec) {
      const sid = Number(qRec.getAttribute("data-sent-quick-record") || 0);
      const lbl = qRec.getAttribute("data-lbl") || "neutral";
      if (sid) applyQuickSentimentOverride("record", sid, lbl).catch((err) => showToast(err.message, true));
      return;
    }
    const edTh = e.target.closest("[data-sent-edit-thread]");
    if (edTh) {
      const tkey = edTh.getAttribute("data-sent-edit-thread") || "";
      const obj = sentimentRowCache.threads.get(tkey);
      if (obj) openSentimentEditModal("thread", obj);
      return;
    }
    const edRec = e.target.closest("[data-sent-edit-record]");
    if (edRec) {
      const sid = Number(edRec.getAttribute("data-sent-edit-record") || 0);
      const obj = sentimentRowCache.records.get(sid);
      if (obj) openSentimentEditModal("record", obj);
      return;
    }
  });

  // Sentiment Manual Edit Modal wiring
  $("#btn-sent-edit-close")?.addEventListener("click", closeSentimentEditModal);
  $("#btn-sent-edit-cancel")?.addEventListener("click", closeSentimentEditModal);
  $("#sent-edit-modal")?.addEventListener("click", (e) => {
    if (e.target === $("#sent-edit-modal")) closeSentimentEditModal();
  });
  $("#sent-edit-label-btns")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-sent-edit-lbl]");
    if (!btn || !sentimentEditCtx) return;
    const lbl = btn.getAttribute("data-sent-edit-lbl") || "neutral";
    sentimentEditCtx.label = lbl;
    if (lbl === "positive" && sentimentEditCtx.score < 0.18) sentimentEditCtx.score = 0.55;
    else if (lbl === "negative" && sentimentEditCtx.score > -0.18) sentimentEditCtx.score = -0.55;
    else if (lbl === "neutral" && Math.abs(sentimentEditCtx.score) >= 0.18) sentimentEditCtx.score = 0.0;
    syncSentimentEditModalVisuals();
  });
  $("#sent-edit-score")?.addEventListener("input", () => {
    if (!sentimentEditCtx) return;
    const v = Number($("#sent-edit-score").value || 0);
    sentimentEditCtx.score = v;
    sentimentEditCtx.label = v >= 0.18 ? "positive" : (v <= -0.18 ? "negative" : "neutral");
    syncSentimentEditModalVisuals();
  });
  $("#sent-edit-emotions")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-sent-emo]");
    if (!btn || !sentimentEditCtx) return;
    const emo = btn.getAttribute("data-sent-emo");
    const cur = new Set(sentimentEditCtx.emotions || []);
    if (cur.has(emo)) cur.delete(emo);
    else if (cur.size < 3) cur.add(emo);
    sentimentEditCtx.emotions = Array.from(cur);
    syncSentimentEditModalVisuals();
  });
  $("#sent-edit-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!sentimentEditCtx) return;
    const ctx = sentimentEditCtx;
    const customEmo = ($("#sent-edit-custom-emo")?.value || "").trim();
    const emos = (ctx.emotions || []).slice();
    if (customEmo && !emos.includes(customEmo)) emos.push(customEmo);
    const note = ($("#sent-edit-note")?.value || "").trim();
    const prop = !!$("#sent-edit-prop")?.checked;
    const saveBtn = $("#btn-sent-edit-save");
    if (saveBtn) saveBtn.disabled = true;
    try {
      if (ctx.target === "thread") {
        const r = await apiJson("/api/sentiment/thread/override", {
          method: "POST",
          body: JSON.stringify({
            thread_key: ctx.threadKey,
            label: ctx.label,
            score: ctx.score,
            arc: $("#sent-edit-arc")?.value || ctx.arc,
            emotions: emos,
            manual_note: note,
            propagate_to_turns: prop,
          }),
        });
        showToast(`✍️ Zapisano ręczną korektę sentymentu wątku${r?.learned_example_saved ? " • 🎓 nauczono silnik" : ""}`);
      } else {
        const r = await apiJson("/api/sentiment/record/override", {
          method: "POST",
          body: JSON.stringify({
            sentiment_id: ctx.sentimentId,
            label: ctx.label,
            score: ctx.score,
            emotions: emos,
            manual_note: note,
            recompute_parent_thread: prop,
          }),
        });
        showToast(`✍️ Zapisano ręczną korektę wiadomości${r.parent_recomputed ? " (przeliczono wątek)" : ""}${r?.learned_example_saved ? " • 🎓 nauczono silnik" : ""}`);
      }
      const affKey = ctx.threadKey;
      closeSentimentEditModal();
      await refreshSentimentAfterOverride(affKey);
    } catch (err) {
      showToast(`Błąd zapisu korekty: ${err.message}`, true);
    } finally {
      if (saveBtn) saveBtn.disabled = false;
    }
  });
  $("#btn-sent-edit-reset")?.addEventListener("click", async () => {
    if (!sentimentEditCtx) return;
    const ctx = sentimentEditCtx;
    try {
      if (ctx.target === "thread") {
        await apiJson("/api/sentiment/thread/override", {
          method: "POST",
          body: JSON.stringify({ thread_key: ctx.threadKey, reset: true }),
        });
      } else {
        await apiJson("/api/sentiment/record/override", {
          method: "POST",
          body: JSON.stringify({ sentiment_id: ctx.sentimentId, reset: true }),
        });
      }
      const affKey = ctx.threadKey;
      closeSentimentEditModal();
      showToast("↩️ Przywrócono automatyczną ocenę sentymentu");
      await refreshSentimentAfterOverride(affKey);
    } catch (err) {
      showToast(`Błąd resetu: ${err.message}`, true);
    }
  });

  $("#btn-sent-refresh")?.addEventListener("click", () => triggerSentimentFilterUpdate());
  $("#btn-sent-backfill")?.addEventListener("click", () => runSentimentBackfill().catch((err) => showToast(err.message, true)));
  $("#btn-sent-backfill-cancel")?.addEventListener("click", () => cancelSentimentBackfill().catch((err) => showToast(err.message, true)));
  $("#btn-sent-cfg-save")?.addEventListener("click", () => saveSentimentModelConfig().catch((err) => showToast(err.message, true)));
  $("#sent-model-cfg-drawer")?.addEventListener("toggle", (e) => {
    if (e.target.open) loadSentimentModelConfig();
  });
  $("#btn-sent-bf-from-filters")?.addEventListener("click", () => copyActiveFiltersToSentimentBackfill());
  $("#btn-sent-bf-reset")?.addEventListener("click", () => resetSentimentBackfillScope());
  $("#sent-bf-category")?.addEventListener("change", () => populateSentimentBackfillTargetDropdown());
  $("#sent-bf-platform")?.addEventListener("change", () => populateSentimentBackfillTargetDropdown());
  $("#sent-bf-days")?.addEventListener("change", () => {
    if ($("#sent-bf-date-from")) $("#sent-bf-date-from").value = "";
    if ($("#sent-bf-date-to")) $("#sent-bf-date-to").value = "";
    updateSentimentBackfillScopePreview();
  });
  ["#sent-bf-chat", "#sent-bf-speaker", "#sent-bf-date-from", "#sent-bf-date-to", "#sent-bf-force"].forEach((sel) => {
    $(sel)?.addEventListener("change", () => updateSentimentBackfillScopePreview());
  });
  $("#btn-sent-ai-summary")?.addEventListener("click", () => runSentimentAiSummary().catch((err) => showToast(err.message, true)));

  $("#sent-speakers-tbody")?.addEventListener("click", (e) => {
    const tr = e.target.closest("[data-sent-pick-speaker]");
    if (!tr || e.target.closest("[data-open-person]")) return;
    const sp = tr.getAttribute("data-sent-pick-speaker") || "";
    const sel = $("#sent-speaker");
    if (sel) {
      const nextSp = sel.value === sp ? "" : sp;
      if (window.AlfredListKit?.restoreSelectValue) {
        window.AlfredListKit.restoreSelectValue(sel, nextSp, "");
      } else {
        sel.value = nextSp;
      }
      if (window.AlfredListKit?.syncMultiFilter) window.AlfredListKit.syncMultiFilter("#sent-speaker");
      triggerSentimentFilterUpdate();
    }
  });
  $("#sent-chats-tbody")?.addEventListener("click", (e) => {
    const bfBtn = e.target.closest("[data-sent-bf-chat]");
    if (bfBtn) {
      e.stopPropagation();
      const cid = bfBtn.getAttribute("data-sent-bf-chat") || "";
      const plat = bfBtn.getAttribute("data-sent-bf-plat") || "";
      const hit = (sentimentBackfillTargetsCache || []).find(
        (t) => (t.chat_id === cid || t.channel_key === cid) && (!plat || t.platform === plat)
      );
      const targetVal = hit ? hit.target_key : (plat ? `${plat}::${cid}` : cid);
      const needsForce = hit ? Number(hit.pending_count || 0) === 0 : true;
      if ($("#sent-bf-category")) $("#sent-bf-category").value = "all";
      if ($("#sent-bf-platform")) $("#sent-bf-platform").value = plat;
      populateSentimentBackfillTargetDropdown();
      if ($("#sent-bf-chat") && Array.from($("#sent-bf-chat").options).some((o) => o.value === targetVal)) {
        $("#sent-bf-chat").value = targetVal;
      }
      if ($("#sent-bf-force")) $("#sent-bf-force").checked = needsForce;
      updateSentimentBackfillScopePreview();
      runSentimentBackfill({
        category: "all",
        platform: plat,
        chat_id: targetVal,
        days: Number($("#sent-bf-days")?.value ?? 0),
        date_from: ($("#sent-bf-date-from")?.value || "").trim(),
        date_to: ($("#sent-bf-date-to")?.value || "").trim(),
        force_recompute: needsForce,
      }).catch((err) => showToast(err.message, true));
      return;
    }
    const tr = e.target.closest("[data-sent-pick-chat]");
    if (!tr || e.target.closest("[data-open-chat-thread]")) return;
    const cid = tr.getAttribute("data-sent-pick-chat") || "";
    const sel = $("#sent-chat");
    if (sel) {
      const nextCid = sel.value === cid ? "" : cid;
      if (window.AlfredListKit?.restoreSelectValue) {
        window.AlfredListKit.restoreSelectValue(sel, nextCid, "");
      } else {
        sel.value = nextCid;
      }
      if (window.AlfredListKit?.syncMultiFilter) window.AlfredListKit.syncMultiFilter("#sent-chat");
      triggerSentimentFilterUpdate();
    }
  });
  $("#sent-kpi-grid")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-sent-jump-cat]");
    if (!btn) return;
    const targetCat = btn.getAttribute("data-sent-jump-cat") || "all";
    sentimentActiveCat = sentimentActiveCat === targetCat ? "all" : targetCat;
    if ($("#sent-chat")) $("#sent-chat").value = "";
    if (window.AlfredListKit?.syncMultiFilter) window.AlfredListKit.syncMultiFilter("#sent-chat");
    triggerSentimentFilterUpdate(btn);
  });

  // Logs (explicit "Szukaj" on filter; quick service chips apply immediately!)
  const logFilterSearchBar = _wireSearch({
    controls: ["#log-filter"],
    button: "#btn-log-filter-search",
    target: "#docker-logs-pre",
    label: "⏳ Filtrowanie logów…",
    onSearch: () => {
      try { sessionStorage.setItem("alfred_log_filter", $("#log-filter")?.value || ""); } catch {}
      renderFilteredDockerLogs();
    },
  });
  const logFetchSearchBar = _wireSearch({
    controls: ["#log-service", "#log-tail"],
    button: "#btn-load-logs",
    target: "#docker-logs-pre",
    label: "⏳ Pobieranie logów…",
    onSearch: () => {
      logFilterSearchBar.clearDirty();
      dockerLogsRawCache = "";
      try { sessionStorage.setItem("alfred_log_filter", $("#log-filter")?.value || ""); } catch {}
      return loadDockerLogs().catch((e) => showToast(e.message, true));
    },
  });
  $("#log-autotail")?.addEventListener("change", () => {
    if (logAutoTailTimer) { clearInterval(logAutoTailTimer); logAutoTailTimer = null; }
    if ($("#log-autotail").checked) {
      loadDockerLogs().catch(() => {});
      logAutoTailTimer = setInterval(() => {
        if (!document.hidden && activeTab === "system" && activeSubtabs.system === "logs") loadDockerLogs().catch(() => {});
      }, 3000);
    }
  });
});

// Shared bridge for workspace.js and list_kit.js (zero global lexical collisions)
window.AlfredBridge = {
  renderDebugInspector,
  ensureKgExplorer,
  getKgCache: () => kgCache,
  getSentimentLastOverview: () => sentimentLastOverview,
  getPersonsCache: () => personsCache,
  getContactsCache: () => contactsCache,
  getBridgeChatsCache: () => bridgeChatsCache,
  getBridgeIgnoredCache: () => bridgeIgnoredCache,
  getBackfillCatalogAll: () => backfillCatalogAll,
  loadMemoryBrowse,
  loadMemory,
  loadKG,
  loadPersonsTab,
  loadBiometricsStatus,
  loadBiometricsInbox,
  loadBiometricsL1Attribution,
  loadProactiveTab,
  describeCalendarTimingClient,
  calendarDayPillHtml,
  loadBridgesTab,
  loadBackfillChatsCatalog,
  loadOverview,
  openReclassifyModal,
  triggerSentimentFilterUpdate: () => {
    runSentimentAsyncSearch({ append: false });
    loadSentimentTab({ skipSearchReset: true }).catch((err) => showToast(err.message, true));
  },
  openPersonModalById: (pid) => {
    const p = findPersonInCache(pid);
    if (p) openPersonModal(p);
  },
  getChatRequestContext: (question) => {
    const uid = window.AlfredAuth?.getCurrentUserId?.() || window.AlfredHousehold?.primaryAdultId?.() || "przemek";
    const rawSpeaker = $("#chat-speaker")?.value || uid;
    const speaker = rawSpeaker === "auto" ? (lastBiometricSpeaker || uid) : rawSpeaker;
    const defMode = window.AlfredHousehold?.soloModeFor?.(speaker) || "SOLO_PRZEMEK";
    return {
      question,
      speaker,
      zone: $("#chat-zone")?.value || "biuro",
      house_mode: $("#chat-house-mode")?.value || defMode,
      channel: $("#chat-channel")?.value || "public",
      chat_mode: $("#chat-mode")?.value || "auto",
      children_present: !!$("#chat-children")?.checked,
      remote_audience: !!$("#chat-remote")?.checked,
      private_mode: !!$("#chat-private")?.checked,
      save_to_memory: false,
      voice_reply: false,
      enable_fillers: false,
    };
  },
};
