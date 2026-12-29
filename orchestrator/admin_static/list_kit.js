/**
 * Alfred Unified List, Filter, Date-Preset & Bulk-Action Kit
 *
 * Provides one consistent UX across EVERY table and card list in the Admin Panel:
 *  - Standardized Polish date presets (Wszystkie / 24 h / Ost. 7 dni / Ost. 30 dni / > 30 dni / > 90 dni
 *    plus future-aware Dziś / Nast. 7 dni / Nast. 30 dni for agendas/calendars)
 *  - Custom Od: / Do: date inputs synchronized with presets + live text search + visible/total counter
 *  - Multi-select checkboxes with "Select all visible" + Shift+Click range selection
 *  - Sticky unified Bulk Action Bar (.uni-bulk-bar) mirroring EVERY single-item action in bulk
 *    with optional inline target pickers (Person / Scope) and live batch progress indicator
 *  - Zero global lexical collisions (IIFE-wrapped, exposes window.AlfredListKit)
 */
(function () {
  "use strict";

  const $id = (id) => document.getElementById(id);

  function _esc(s) {
    if (typeof window.esc === "function") return window.esc(s);
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function _toast(msg, isErr) {
    if (typeof window.showToast === "function") return window.showToast(msg, !!isErr);
    console[isErr ? "error" : "log"]("[ListKit]", msg);
  }

  async function _apiJson(url, opts) {
    if (typeof window.apiJson === "function") return window.apiJson(url, opts);
    const res = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(opts && opts.headers ? opts.headers : {}) },
      ...(opts || {}),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || data.detail || `HTTP ${res.status}`);
    return data;
  }

  // ---------------------------------------------------------------------------
  // STANDARDIZED DATE PRESETS & POLISH/ISO DATE PARSING
  // ---------------------------------------------------------------------------

  const DATE_PRESETS = [
    { key: "all", label: "🌐 Wszystkie", title: "Pokaż wszystkie elementy niezależnie od daty" },
    { key: "last_1", label: "🕒 24 h", title: "Ostatnie 24 godziny" },
    { key: "last_7", label: "🆕 Ost. 7 dni", title: "Ostatnie 7 dni" },
    { key: "last_30", label: "📆 Ost. 30 dni", title: "Ostatnie 30 dni" },
    { key: "older_30", label: "⌛ > 30 dni", title: "Starsze niż 30 dni" },
    { key: "older_90", label: "⌛ > 90 dni", title: "Starsze niż 90 dni" },
  ];

  const FUTURE_DATE_PRESETS = [
    { key: "all", label: "🌐 Wszystkie", title: "Wszystkie terminy" },
    { key: "today", label: "☀️ Dzisiaj", title: "Tylko dzisiejsze (w tym trwające wielodniowe)" },
    { key: "tomorrow", label: "🌅 Jutro", title: "Tylko jutrzejsze" },
    { key: "this_week", label: "📅 W tym tyg.", title: "Od dziś do końca bieżącego tygodnia (niedziela)" },
    { key: "next_week", label: "🗓️ Za tydzień", title: "Przyszły tydzień (poniedziałek–niedziela)" },
    { key: "next_30", label: "📆 Nast. 30 dni", title: "Od dziś przez najbliższe 30 dni" },
  ];

  function isoDateOffset(deltaDays) {
    const d = new Date();
    d.setHours(12, 0, 0, 0);
    d.setDate(d.getDate() + deltaDays);
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  function presetToDateBounds(key) {
    const today = isoDateOffset(0);
    const now = new Date();
    const isoWd = (now.getDay() + 6) % 7; // 0=Mon .. 6=Sun
    const daysToSunday = 6 - isoWd;
    switch (key) {
      case "last_1":
        return { from: isoDateOffset(-1), to: "" };
      case "last_7":
        return { from: isoDateOffset(-7), to: "" };
      case "last_30":
        return { from: isoDateOffset(-30), to: "" };
      case "older_30":
        return { from: "", to: isoDateOffset(-30) };
      case "older_90":
        return { from: "", to: isoDateOffset(-90) };
      case "today":
        return { from: today, to: today };
      case "tomorrow": {
        const tom = isoDateOffset(1);
        return { from: tom, to: tom };
      }
      case "this_week":
        return { from: today, to: isoDateOffset(daysToSunday) };
      case "next_week":
        return { from: isoDateOffset(daysToSunday + 1), to: isoDateOffset(daysToSunday + 7) };
      case "next_7":
        return { from: today, to: isoDateOffset(7) };
      case "next_30":
        return { from: today, to: isoDateOffset(30) };
      case "all":
      default:
        return { from: "", to: "" };
    }
  }

  /**
   * Extract epoch ms from Polish / ISO / relative date text inside a table cell or card.
   * When multiple dates appear (e.g. "01.10.2026 → 27.12.2026"), returns the latest one.
   */
  function parseAnyDateMs(rawText) {
    const s = String(rawText || "").trim();
    if (!s || s === "—") return null;

    const candidates = [];

    // 1. ISO YYYY-MM-DD[T| ]HH:MM[:SS]
    const isoRe = /(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?)?/g;
    let m;
    while ((m = isoRe.exec(s)) !== null) {
      const yr = Number(m[1]);
      const mo = Number(m[2]) - 1;
      const dy = Number(m[3]);
      const hr = m[4] ? Number(m[4]) : 12;
      const mi = m[5] ? Number(m[5]) : 0;
      const se = m[6] ? Number(m[6]) : 0;
      if (yr >= 1990 && yr <= 2100 && mo >= 0 && mo <= 11 && dy >= 1 && dy <= 31) {
        const ms = new Date(yr, mo, dy, hr, mi, se).getTime();
        if (Number.isFinite(ms)) candidates.push(ms);
      }
    }

    // 2. Polish DD.MM.YYYY[, ]HH:MM[:SS] or DD.MM.YYYY
    const plRe = /(\d{1,2})\.(\d{1,2})\.(\d{4})(?:[, ]+(\d{1,2}):(\d{2})(?::(\d{2}))?)?/g;
    while ((m = plRe.exec(s)) !== null) {
      const dy = Number(m[1]);
      const mo = Number(m[2]) - 1;
      const yr = Number(m[3]);
      const hr = m[4] ? Number(m[4]) : 12;
      const mi = m[5] ? Number(m[5]) : 0;
      const se = m[6] ? Number(m[6]) : 0;
      if (yr >= 1990 && yr <= 2100 && mo >= 0 && mo <= 11 && dy >= 1 && dy <= 31) {
        const ms = new Date(yr, mo, dy, hr, mi, se).getTime();
        if (Number.isFinite(ms)) candidates.push(ms);
      }
    }

    if (candidates.length) {
      return Math.max.apply(null, candidates);
    }

    // 3. Relative Polish labels (used in upcoming reminders / calendar)
    const low = s.toLowerCase();
    const now = new Date();
    if (/\b(dziś|dzisiaj|trwa\s+dziś|trwa\s+teraz)\b/.test(low)) {
      return new Date(now.getFullYear(), now.getMonth(), now.getDate(), 12, 0, 0).getTime();
    }
    if (/\bjutro\b/.test(low)) {
      return new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1, 12, 0, 0).getTime();
    }
    if (/\bpojutrze\b/.test(low)) {
      return new Date(now.getFullYear(), now.getMonth(), now.getDate() + 2, 12, 0, 0).getTime();
    }
    if (/\bwczoraj\b/.test(low)) {
      return new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1, 12, 0, 0).getTime();
    }
    return null;
  }

  function matchesDateFilter(ms, fromStr, toStr, endMs) {
    if (!fromStr && !toStr) return true;
    if (ms === null || !Number.isFinite(ms)) return false;
    const hiMs = endMs !== undefined && endMs !== null && Number.isFinite(endMs) ? Math.max(ms, endMs) : ms;
    if (fromStr) {
      const p = fromStr.split("-").map(Number);
      if (p.length === 3) {
        const startMs = new Date(p[0], p[1] - 1, p[2], 0, 0, 0, 0).getTime();
        if (hiMs < startMs) return false;
      }
    }
    if (toStr) {
      const p = toStr.split("-").map(Number);
      if (p.length === 3) {
        const boundEndMs = new Date(p[0], p[1] - 1, p[2], 23, 59, 59, 999).getTime();
        if (ms > boundEndMs) return false;
      }
    }
    return true;
  }

  // ---------------------------------------------------------------------------
  // CONCURRENT BATCH RUNNER WITH LIVE PROGRESS
  // ---------------------------------------------------------------------------

  async function runBatch(items, fn, opts) {
    const cfg = opts || {};
    const list = Array.isArray(items) ? items : [];
    const total = list.length;
    if (!total) return { ok: 0, fail: 0, errors: [] };

    const concurrency = Math.max(1, Math.min(Number(cfg.concurrency || 3), 8));
    const progressEl = cfg.progressEl || null;
    const label = cfg.label || "Przetwarzanie";

    let done = 0;
    let ok = 0;
    let fail = 0;
    const errors = [];
    let cursor = 0;

    const updateProgress = () => {
      if (!progressEl) return;
      progressEl.classList.remove("hidden");
      progressEl.textContent = `⏳ ${label}: ${done}/${total}…`;
    };
    updateProgress();

    async function worker() {
      while (cursor < total) {
        const idx = cursor++;
        const item = list[idx];
        try {
          await fn(item, idx);
          ok += 1;
        } catch (err) {
          fail += 1;
          errors.push(err && err.message ? err.message : String(err));
        } finally {
          done += 1;
          updateProgress();
        }
      }
    }

    const workers = [];
    for (let i = 0; i < Math.min(concurrency, total); i++) {
      workers.push(worker());
    }
    await Promise.all(workers);

    if (progressEl) {
      progressEl.classList.add("hidden");
      progressEl.textContent = "";
    }
    return { ok, fail, errors };
  }

  // ---------------------------------------------------------------------------
  // PERSON PICKER HELPER (SYNCS LIVE WITH PERSONS CATALOG)
  // ---------------------------------------------------------------------------

  function populatePersonSelect(sel, placeholder) {
    if (!sel) return;
    const persons = (window.AlfredBridge && window.AlfredBridge.getPersonsCache && window.AlfredBridge.getPersonsCache()) || [];
    const ph = placeholder || "Wybierz osobę…";
    const sig = `${ph}|${persons.length}|${persons.map((p) => `${p.person_id}:${p.display_name || ""}`).join(",")}`;
    if (sel.dataset.uniPersonsSig === sig && sel.options.length > 0) return;
    sel.dataset.uniPersonsSig = sig;
    const prev = sel.value || "";
    const opts = [`<option value="">${_esc(ph)}</option>`];
    for (const p of persons) {
      opts.push(`<option value="${_esc(p.person_id)}">${_esc(p.display_name || p.person_id)} (${_esc(p.relation || p.person_id)})</option>`);
    }
    sel.innerHTML = opts.join("");
    if (prev && Array.from(sel.options).some((o) => o.value === prev)) {
      sel.value = prev;
    }
  }

  // ---------------------------------------------------------------------------
  // SHIFT+CLICK RANGE SELECTION HELPER FOR ANY CHECKBOX GROUP
  // ---------------------------------------------------------------------------

  function wireShiftSelect(containerEl, checkboxSelector, onRangeChanged) {
    if (!containerEl || containerEl.dataset.uniShiftWired) return;
    containerEl.dataset.uniShiftWired = "1";
    let lastCheckedEl = null;

    containerEl.addEventListener("click", (e) => {
      const cb = e.target && e.target.closest ? e.target.closest(checkboxSelector) : null;
      if (!cb || cb.disabled) return;
      if (e.shiftKey && lastCheckedEl && lastCheckedEl !== cb && containerEl.contains(lastCheckedEl)) {
        const all = Array.from(containerEl.querySelectorAll(checkboxSelector)).filter((el) => {
          if (el.disabled) return false;
          const row = el.closest("tr, .inbox-item, .bio-inbox-item, .uni-card-item");
          return !row || (!row.classList.contains("uni-row-hidden") && !row.classList.contains("uni-lazy-hidden"));
        });
        const a = all.indexOf(lastCheckedEl);
        const b = all.indexOf(cb);
        if (a >= 0 && b >= 0) {
          const lo = Math.min(a, b);
          const hi = Math.max(a, b);
          const state = cb.checked;
          const changed = [];
          for (let i = lo; i <= hi; i++) {
            if (all[i].checked !== state) {
              all[i].checked = state;
              changed.push(all[i]);
            }
          }
          if (typeof onRangeChanged === "function") onRangeChanged(changed, state);
        }
      }
      lastCheckedEl = cb;
    });
  }

  // ---------------------------------------------------------------------------
  // SERVER-SIDE DATE PRESET STRIP HELPER
  // ---------------------------------------------------------------------------

  function attachServerDatePresets(cfg) {
    const container = typeof cfg.container === "string" ? $id(cfg.container) : cfg.container;
    const fromInput = typeof cfg.fromInput === "string" ? $id(cfg.fromInput) : cfg.fromInput;
    const toInput = typeof cfg.toInput === "string" ? $id(cfg.toInput) : cfg.toInput;
    if (!container || !fromInput || !toInput) return null;
    if (container.dataset.uniPresetAttached) return null;
    container.dataset.uniPresetAttached = "1";

    const presets = cfg.presets || DATE_PRESETS;
    const labelText = cfg.label || "Szybkie daty:";

    container.classList.add("uni-preset-strip");
    container.innerHTML =
      `<span class="muted-note uni-preset-lbl">${_esc(labelText)}</span>` +
      presets
        .map(
          (p) =>
            `<button type="button" class="chip uni-preset-chip${p.key === (cfg.defaultPreset || "all") ? " is-active" : ""}" data-uni-srv-preset="${_esc(p.key)}" title="${_esc(p.title || p.label)}">${_esc(p.label)}</button>`
        )
        .join("");

    const setActiveChip = (key) => {
      container.querySelectorAll("[data-uni-srv-preset]").forEach((btn) => {
        btn.classList.toggle("is-active", btn.getAttribute("data-uni-srv-preset") === key);
      });
    };

    container.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-uni-srv-preset]");
      if (!btn) return;
      const key = btn.getAttribute("data-uni-srv-preset") || "all";
      const bounds = presetToDateBounds(key);
      fromInput.value = bounds.from;
      toInput.value = bounds.to;
      setActiveChip(key);
      container.closest(".card, .subpanel, .subcard")?.querySelectorAll(".btn-search-dirty").forEach((b) => b.classList.remove("btn-search-dirty"));
      if (typeof cfg.onApply === "function") {
        withLoading(cfg.target || null, () => cfg.onApply(key, bounds), {
          buttons: [btn],
          isChip: true,
          label: "⏳ Filtrowanie…",
          minMs: 180,
        });
      }
    });

    const onManualDate = () => {
      if (!fromInput.value && !toInput.value) setActiveChip("all");
      else setActiveChip("");
    };
    fromInput.addEventListener("change", onManualDate);
    toInput.addEventListener("change", onManualDate);

    return { setActiveChip };
  }

  // ---------------------------------------------------------------------------
  // REUSABLE INTERSECTION-OBSERVER LAZY LOAD SENTINEL
  // ---------------------------------------------------------------------------

  const _loadMoreObservers = new WeakMap();

  function observeLoadMore(el, callback, opts) {
    const target = typeof el === "string" ? $id(el) : el;
    if (!target || typeof callback !== "function") return null;
    if (_loadMoreObservers.has(target)) {
      const prev = _loadMoreObservers.get(target);
      try { prev.disconnect(); } catch {}
      _loadMoreObservers.delete(target);
    }
    if (typeof window.IntersectionObserver !== "function") return null;
    const cfg = opts || {};
    const rootMargin = cfg.rootMargin || "240px 0px";
    let inFlight = false;
    let lastTriggerMs = 0;
    const io = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (!entry.isIntersecting) continue;
          if (inFlight) continue;
          if (target.classList.contains("hidden") || target.disabled) continue;
          if (target.offsetParent === null) continue;
          const now = Date.now();
          if (now - lastTriggerMs < 220) continue;
          lastTriggerMs = now;
          inFlight = true;
          Promise.resolve()
            .then(() => callback(target))
            .catch(() => {})
            .finally(() => {
              setTimeout(() => {
                inFlight = false;
              }, 160);
            });
        }
      },
      { root: cfg.root || null, rootMargin, threshold: 0.01 }
    );
    io.observe(target);
    _loadMoreObservers.set(target, io);
    return io;
  }

  // ---------------------------------------------------------------------------
  // MULTI-SELECT + GUARANTEED "WSZYSCY / WSZYSTKIE" PARAMETER FILTER ENGINE
  // ---------------------------------------------------------------------------

  function splitMultiFilter(raw) {
    const s = String(raw ?? "").trim();
    if (!s) return [];
    const low = s.toLowerCase();
    if (low === "all" || low === "wszyscy" || low === "wszystkie") return [];
    return s
      .split(",")
      .map((x) => x.trim())
      .filter((x) => x && x.toLowerCase() !== "all");
  }

  function matchesMultiFilter(actualVal, filterVal, opts) {
    const tokens = splitMultiFilter(filterVal);
    if (!tokens.length) return true;
    const cfg = opts || {};
    if (typeof cfg.test === "function") {
      return tokens.some((tok) => cfg.test(actualVal, tok));
    }
    const actual = String(actualVal ?? "").trim().toLowerCase();
    if (cfg.includes) {
      return tokens.some((tok) => actual.includes(tok.toLowerCase()));
    }
    return tokens.some((tok) => actual === tok.toLowerCase());
  }

  const multiFilterRegistry = new WeakMap();
  const multiFilterAllSelects = new Set();
  let _openMultiFilterPanel = null;
  let _mfGlobalListenersWired = false;

  function _closeOpenMultiFilter() {
    if (_openMultiFilterPanel) {
      _openMultiFilterPanel.classList.add("hidden");
      const trig = _openMultiFilterPanel.parentNode?.querySelector(".mf-trigger");
      if (trig) trig.setAttribute("aria-expanded", "false");
      _openMultiFilterPanel = null;
    }
  }

  function _ensureMfGlobalListeners() {
    if (_mfGlobalListenersWired) return;
    _mfGlobalListenersWired = true;
    document.addEventListener("click", (e) => {
      if (!_openMultiFilterPanel) return;
      const wrap = _openMultiFilterPanel.closest(".mf-wrap");
      if (wrap && wrap.contains(e.target)) return;
      _closeOpenMultiFilter();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && _openMultiFilterPanel) {
        _closeOpenMultiFilter();
      }
    });
  }

  function enhanceMultiFilter(selectOrId, opts) {
    const sel = typeof selectOrId === "string" ? $id(selectOrId) : selectOrId;
    if (!sel || sel.tagName !== "SELECT") return null;
    if (multiFilterRegistry.has(sel)) {
      const existing = multiFilterRegistry.get(sel);
      existing.sync();
      return existing;
    }

    _ensureMfGlobalListeners();
    const cfg = opts || {};
    const ensureAll = cfg.ensureAll !== false;
    const defaultAllLabel = cfg.allLabel || "🌐 Wszystkie";
    const defaultAllValue = cfg.allValue !== undefined ? String(cfg.allValue) : "";

    const wrap = document.createElement("div");
    wrap.className = "mf-wrap hidden";
    wrap.dataset.mfFor = sel.id || "";

    const trigger = document.createElement("button");
    trigger.type = "button";
    trigger.className = "mf-trigger";
    trigger.setAttribute("aria-haspopup", "listbox");
    trigger.setAttribute("aria-expanded", "false");
    trigger.innerHTML = '<span class="mf-trigger-lbl"></span><span class="mf-caret">▾</span>';

    const panel = document.createElement("div");
    panel.className = "mf-panel hidden";
    panel.setAttribute("role", "listbox");

    const searchInp = document.createElement("input");
    searchInp.type = "search";
    searchInp.className = "mf-search hidden";
    searchInp.placeholder = "🔎 Szukaj opcji…";

    const listEl = document.createElement("div");
    listEl.className = "mf-list";

    const footerEl = document.createElement("div");
    footerEl.className = "mf-footer";
    const btnAll = document.createElement("button");
    btnAll.type = "button";
    btnAll.className = "btn btn-ghost btn-xs";
    btnAll.textContent = "Wszystkie";
    const btnDone = document.createElement("button");
    btnDone.type = "button";
    btnDone.className = "btn btn-primary btn-xs";
    btnDone.textContent = "Gotowe";
    footerEl.appendChild(btnAll);
    footerEl.appendChild(btnDone);

    panel.appendChild(searchInp);
    panel.appendChild(listEl);
    panel.appendChild(footerEl);
    wrap.appendChild(trigger);
    wrap.appendChild(panel);

    if (sel.parentNode) {
      sel.parentNode.insertBefore(wrap, sel.nextSibling);
    }

    let selfMutating = false;
    let mfObs = null;

    function flushMfObs() {
      if (mfObs) mfObs.takeRecords();
    }

    function getRealOptions() {
      return Array.from(sel.options).filter((o) => !o.dataset.mfSynthetic);
    }

    function findAllOption(realOpts) {
      return (
        realOpts.find((o) => o.value === "" || o.value.toLowerCase() === "all") || null
      );
    }

    function getConcreteOptions(realOpts, allOpt) {
      return realOpts.filter((o) => {
        if (o === allOpt) return false;
        if (o.hidden || o.disabled) return false;
        const st = o.style && o.style.display;
        if (st === "none") return false;
        return true;
      });
    }

    function setSelectValues(selectedVals, emitChange) {
      const realOpts = getRealOptions();
      const allOpt = findAllOption(realOpts);
      const concrete = getConcreteOptions(realOpts, allOpt);
      const allVal = allOpt ? allOpt.value : defaultAllValue;

      const validSet = new Set(concrete.map((o) => o.value));
      const clean = [];
      for (const v of selectedVals) {
        if (validSet.has(v) && !clean.includes(v)) clean.push(v);
      }

      selfMutating = true;
      try {
        sel.querySelectorAll("option[data-mf-synthetic='1']").forEach((o) => o.remove());
        if (!clean.length || (concrete.length > 0 && clean.length >= concrete.length)) {
          sel.value = allVal;
        } else if (clean.length === 1) {
          sel.value = clean[0];
        } else {
          const syn = document.createElement("option");
          syn.value = clean.join(",");
          syn.textContent = `${clean.length} wybrane`;
          syn.hidden = true;
          syn.dataset.mfSynthetic = "1";
          sel.appendChild(syn);
          sel.value = syn.value;
        }
      } finally {
        flushMfObs();
        selfMutating = false;
      }

      updateTriggerAndCheckboxes();
      if (emitChange) {
        sel.dispatchEvent(new Event("change", { bubbles: true }));
      }
    }

    function getSelectedValues() {
      const raw = String(sel.value ?? "");
      if (!raw || raw.toLowerCase() === "all") return [];
      const realOpts = getRealOptions();
      if (realOpts.some((o) => o.value === raw)) return [raw];
      return splitMultiFilter(raw);
    }

    function updateTriggerAndCheckboxes() {
      const realOpts = getRealOptions();
      const allOpt = findAllOption(realOpts);
      const concrete = getConcreteOptions(realOpts, allOpt);
      const allLabel = (allOpt ? allOpt.textContent : defaultAllLabel).trim() || defaultAllLabel;
      const picked = getSelectedValues();
      const pickedSet = new Set(picked);

      const lblEl = trigger.querySelector(".mf-trigger-lbl");
      if (lblEl) {
        if (!picked.length) {
          lblEl.textContent = allLabel;
        } else if (picked.length === 1) {
          const m = concrete.find((o) => o.value === picked[0]);
          lblEl.textContent = (m ? m.textContent : picked[0]).trim();
        } else if (picked.length === 2) {
          const names = picked.map((v) => {
            const m = concrete.find((o) => o.value === v);
            const t = (m ? m.textContent : v).trim().replace(/\s*\([^)]*\)\s*$/, "");
            return t.length > 18 ? t.slice(0, 17) + "…" : t;
          });
          lblEl.textContent = `${names.join(", ")}`;
        } else {
          const base = allLabel.replace(/^[^\p{L}\p{N}]+\s*/u, "").split(" ")[0] || "Wybrano";
          lblEl.textContent = `${base}: ${picked.length} wybrane`;
        }
      }
      trigger.classList.toggle("mf-has-selection", picked.length > 0);
      trigger.title = sel.title || allLabel;

      const allCb = listEl.querySelector("input[data-mf-all='1']");
      if (allCb) allCb.checked = picked.length === 0;
      listEl.querySelectorAll("input[data-mf-val]").forEach((cb) => {
        cb.checked = pickedSet.has(cb.getAttribute("data-mf-val"));
      });
    }

    function sync() {
      if (selfMutating) return;
      selfMutating = true;
      try {
        let realOpts = getRealOptions();
        let allOpt = findAllOption(realOpts);
        if (ensureAll && !allOpt && realOpts.length >= 2) {
          const prevVal = sel.value;
          const opt = document.createElement("option");
          opt.value = defaultAllValue;
          opt.textContent = defaultAllLabel;
          opt.dataset.mfAutoAll = "1";
          sel.insertBefore(opt, sel.firstChild);
          if (prevVal && Array.from(sel.options).some((o) => o.value === prevVal)) {
            sel.value = prevVal;
          }
          realOpts = getRealOptions();
          allOpt = opt;
        }

        const concrete = getConcreteOptions(realOpts, allOpt);
        const selHidden = sel.classList.contains("hidden");
        const useMulti = !selHidden && concrete.length > 2;
        if (!useMulti) {
          sel.classList.remove("mf-native-hidden");
          wrap.classList.add("hidden");
          if (_openMultiFilterPanel === panel) _closeOpenMultiFilter();
          return;
        }

        sel.classList.add("mf-native-hidden");
        wrap.classList.remove("hidden");

        const allLabel = (allOpt ? allOpt.textContent : defaultAllLabel).trim() || defaultAllLabel;
        const sig = `${allLabel}|${concrete.map((o) => `${o.value}=${o.textContent}`).join("||")}`;
        if (listEl.dataset.mfSig !== sig) {
          listEl.dataset.mfSig = sig;
          const html = [
            `<label class="mf-opt mf-opt-all"><input type="checkbox" data-mf-all="1" /><span>${_esc(allLabel)}</span></label>`,
          ];
          for (const o of concrete) {
            html.push(
              `<label class="mf-opt" data-mf-label="${_esc((o.textContent || "").toLowerCase())}"><input type="checkbox" data-mf-val="${_esc(o.value)}" /><span>${_esc(o.textContent)}</span></label>`
            );
          }
          listEl.innerHTML = html.join("");
          searchInp.classList.toggle("hidden", concrete.length <= 8);
          searchInp.value = "";
        }
      } finally {
        flushMfObs();
        selfMutating = false;
      }
      updateTriggerAndCheckboxes();
    }

    trigger.addEventListener("click", (e) => {
      e.stopPropagation();
      const willOpen = panel.classList.contains("hidden");
      _closeOpenMultiFilter();
      if (willOpen) {
        updateTriggerAndCheckboxes();
        panel.classList.remove("hidden");
        panel.classList.remove("mf-align-right");
        trigger.setAttribute("aria-expanded", "true");
        _openMultiFilterPanel = panel;
        const rect = panel.getBoundingClientRect();
        if (rect.right > window.innerWidth - 10) {
          panel.classList.add("mf-align-right");
        }
        if (!searchInp.classList.contains("hidden")) {
          searchInp.focus();
        }
      }
    });

    searchInp.addEventListener("input", () => {
      const q = (searchInp.value || "").trim().toLowerCase();
      listEl.querySelectorAll(".mf-opt[data-mf-label]").forEach((row) => {
        row.classList.toggle("hidden", Boolean(q && !row.dataset.mfLabel.includes(q)));
      });
    });

    listEl.addEventListener("change", (e) => {
      const cb = e.target;
      if (!cb || cb.type !== "checkbox") return;
      if (cb.dataset.mfAll === "1") {
        setSelectValues([], true);
        return;
      }
      const checkedVals = Array.from(listEl.querySelectorAll("input[data-mf-val]:checked")).map((c) =>
        c.getAttribute("data-mf-val")
      );
      setSelectValues(checkedVals, true);
    });

    btnAll.addEventListener("click", () => {
      setSelectValues([], true);
      _closeOpenMultiFilter();
    });
    btnDone.addEventListener("click", () => _closeOpenMultiFilter());

    sel.addEventListener("change", () => {
      if (!selfMutating) updateTriggerAndCheckboxes();
    });

    mfObs = new MutationObserver(() => {
      if (!selfMutating) sync();
    });
    mfObs.observe(sel, { childList: true, attributes: true, subtree: true });

    sync();
    const handle = { select: sel, wrap, sync, update: updateTriggerAndCheckboxes };
    multiFilterRegistry.set(sel, handle);
    multiFilterAllSelects.add(sel);
    return handle;
  }

  function restoreSelectValue(selectOrId, prevVal, fallbackVal) {
    const sel = typeof selectOrId === "string" ? $id(selectOrId) : selectOrId;
    if (!sel) return;
    const fb = fallbackVal !== undefined ? String(fallbackVal) : "";
    const raw = String(prevVal ?? "").trim();
    const realOpts = Array.from(sel.options).filter((o) => !o.dataset.mfSynthetic);
    if (!raw || raw.toLowerCase() === "all") {
      sel.value = realOpts.some((o) => o.value === fb) ? fb : (realOpts[0]?.value ?? "");
      syncMultiFilter(sel);
      return;
    }
    if (realOpts.some((o) => o.value === raw)) {
      sel.value = raw;
      syncMultiFilter(sel);
      return;
    }
    const tokens = splitMultiFilter(raw);
    const valid = tokens.filter((t) => realOpts.some((o) => o.value === t));
    sel.querySelectorAll("option[data-mf-synthetic='1']").forEach((o) => o.remove());
    if (valid.length === 1) {
      sel.value = valid[0];
    } else if (valid.length > 1) {
      const syn = document.createElement("option");
      syn.value = valid.join(",");
      syn.textContent = `${valid.length} wybrane`;
      syn.hidden = true;
      syn.dataset.mfSynthetic = "1";
      sel.appendChild(syn);
      sel.value = syn.value;
    } else {
      sel.value = realOpts.some((o) => o.value === fb) ? fb : (realOpts[0]?.value ?? "");
    }
    syncMultiFilter(sel);
  }

  function syncMultiFilter(selectOrId) {
    const sel = typeof selectOrId === "string" ? $id(selectOrId) : selectOrId;
    if (!sel) return;
    const h = multiFilterRegistry.get(sel);
    if (h) h.sync();
  }

  function syncAllMultiFilters() {
    for (const sel of multiFilterAllSelects) {
      const h = multiFilterRegistry.get(sel);
      if (h) h.sync();
    }
  }

  // ---------------------------------------------------------------------------
  // VISUAL LOADING INDICATOR FOR LISTS, TABLES, CARDS & SEARCH BUTTONS
  // ---------------------------------------------------------------------------

  function _resolveLoadingHost(target) {
    const el = typeof target === "string"
      ? (target.startsWith("#") ? $id(target.slice(1)) : document.querySelector(target))
      : target;
    if (!el) return null;
    if (el.tagName === "TBODY" || el.tagName === "TABLE") {
      return el.closest(".table-wrap") || el.parentElement || el;
    }
    return el;
  }

  function _resolveLoadingHosts(targets) {
    if (!targets) return [];
    const arr = Array.isArray(targets) ? targets : [targets];
    const out = [];
    for (const t of arr) {
      const h = _resolveLoadingHost(t);
      if (h && !out.includes(h)) out.push(h);
    }
    return out;
  }

  function setLoading(targets, isLoading, opts) {
    const cfg = opts || {};
    const label = cfg.label || "⏳ Przeładowywanie…";
    const hosts = _resolveLoadingHosts(targets);
    for (const host of hosts) {
      const cur = Number(host._uniLoadDepth || 0);
      if (isLoading) {
        host._uniLoadDepth = cur + 1;
        host.setAttribute("data-uni-loading-label", label);
        host.classList.add("uni-is-loading");
        host.setAttribute("aria-busy", "true");
      } else {
        const next = Math.max(0, cur - 1);
        host._uniLoadDepth = next;
        if (next === 0) {
          host.classList.remove("uni-is-loading");
          host.removeAttribute("aria-busy");
        }
      }
    }
    const btns = []
      .concat(cfg.button ? [cfg.button] : [])
      .concat(Array.isArray(cfg.buttons) ? cfg.buttons : [])
      .map((x) => (typeof x === "string" ? (x.startsWith("#") ? $id(x.slice(1)) : document.querySelector(x)) : x))
      .filter(Boolean);
    const cls = cfg.isChip ? "chip-is-loading" : "btn-is-loading";
    for (const b of btns) {
      const cur = Number(b._uniBtnLoadDepth || 0);
      if (isLoading) {
        b._uniBtnLoadDepth = cur + 1;
        b.classList.add(cls);
      } else {
        const next = Math.max(0, cur - 1);
        b._uniBtnLoadDepth = next;
        if (next === 0) {
          b.classList.remove("btn-is-loading", "chip-is-loading");
        }
      }
    }
  }

  function withLoading(targets, fn, opts) {
    const cfg = opts || {};
    const minMs = cfg.minMs !== undefined ? Number(cfg.minMs) : 170;
    const t0 = Date.now();
    setLoading(targets, true, cfg);
    let doneCalled = false;
    const finish = () => {
      if (doneCalled) return;
      doneCalled = true;
      const elapsed = Date.now() - t0;
      const wait = Math.max(0, minMs - elapsed);
      if (wait > 0) {
        setTimeout(() => setLoading(targets, false, cfg), wait);
      } else {
        setLoading(targets, false, cfg);
      }
    };
    try {
      const res = typeof fn === "function" ? fn() : null;
      if (res && typeof res.then === "function") {
        return res.then(
          (val) => {
            finish();
            return val;
          },
          (err) => {
            finish();
            throw err;
          }
        );
      }
      finish();
      return res;
    } catch (err) {
      finish();
      throw err;
    }
  }

  // ---------------------------------------------------------------------------
  // EXPLICIT "SZUKAJ" SEARCH-BAR HELPER (CHANGES WAIT FOR BUTTON CLICK / ENTER)
  // ---------------------------------------------------------------------------

  function wireExplicitSearchBar(cfg) {
    const c = cfg || {};
    const resolveEl = (x) => (typeof x === "string" ? (x.startsWith("#") ? $id(x.slice(1)) : $id(x)) : x);
    const btnList = []
      .concat(c.button ? [c.button] : [])
      .concat(Array.isArray(c.buttons) ? c.buttons : [])
      .map(resolveEl)
      .filter(Boolean);
    const ctrlList = (Array.isArray(c.controls) ? c.controls : []).map(resolveEl).filter(Boolean);

    const setDirty = (dirty) => {
      for (const b of btnList) {
        b.classList.toggle("btn-search-dirty", !!dirty);
        if (dirty) {
          if (!b.dataset.origTitle) b.dataset.origTitle = b.title || "";
          b.title = "Masz niezastosowane zmiany filtrów — kliknij Szukaj";
        } else if (b.dataset.origTitle !== undefined) {
          b.title = b.dataset.origTitle;
        }
      }
    };

    const runSearch = () => {
      setDirty(false);
      if (typeof c.onSearch !== "function") return;
      return withLoading(c.target || null, () => c.onSearch(), {
        buttons: btnList,
        label: c.label || "⏳ Wyszukiwanie…",
        minMs: c.minMs !== undefined ? c.minMs : 180,
      });
    };

    for (const el of ctrlList) {
      const tag = (el.tagName || "").toUpperCase();
      const typ = (el.type || "").toLowerCase();
      const mark = () => setDirty(true);
      if (tag === "INPUT" && (typ === "text" || typ === "search" || typ === "number")) {
        el.addEventListener("input", mark);
        el.addEventListener("keydown", (e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            runSearch();
          }
        });
      } else if (tag === "INPUT" && (typ === "date" || typ === "month" || typ === "datetime-local")) {
        el.addEventListener("input", mark);
        el.addEventListener("change", mark);
        el.addEventListener("uni:dateenter", () => runSearch());
      } else {
        el.addEventListener("change", mark);
      }
    }
    for (const b of btnList) {
      b.addEventListener("click", () => runSearch());
    }
    return {
      trigger: runSearch,
      markDirty: () => setDirty(true),
      clearDirty: () => setDirty(false),
    };
  }

  // ---------------------------------------------------------------------------
  // UNIVERSAL POLISH-AWARE CLICKABLE TABLE COLUMN SORTING ENGINE
  // ---------------------------------------------------------------------------

  const NON_SORTABLE_HEADERS = new Set([
    "akcje",
    "akcja",
    "mapuj (1 klik)",
    "przypisz kontakt (1 klik)",
    "ignorowanie",
    "odsłuch / wav",
    "zakres pamięci (1 klik)",
  ]);

  function _stripSortEmoji(s) {
    return String(s ?? "")
      .replace(/^[\p{Extended_Pictographic}\p{Emoji_Presentation}\uFE0F\u200D•·▪▸▾►◄★☆✓✔✖✗✕⚡⚙️🔔🔕⏳🕒📅📆🗓️☀️🌅🟢🔵🟣🟠🟡🔴⚪🌐🏠🔐👤👥👨👩🧒💬💚💙🧾🛒🔁🏷️🏪✨🤖📌📏📦🎯🔄🎭🌊⚖️😊✍️🧠🔍📞]+/gu, "")
      .trim();
  }

  function _isNonSortableTh(th) {
    if (!th) return true;
    if (th.classList.contains("uni-chk-th")) return true;
    if (th.dataset.noSort === "1") return true;
    if (th.querySelector("input[type='checkbox']")) return true;
    const raw = (th.dataset.uniSortOrigLabel || th.textContent || "").replace(/[⇅▲▼]/g, "").trim().toLowerCase();
    if (!raw || NON_SORTABLE_HEADERS.has(raw)) return true;
    return false;
  }

  function _defaultDirForHeader(label) {
    const low = String(label || "").toLowerCase();
    if (/(data|czas|kiedy|dodano|ostatni|zaktualiz|zakończ|termin|start|kwota|koszt|wystąp|wiadomoś|rozmiar|szybkość|wynik|sentyment|ilość|postęp|przetworz)/.test(low)) {
      return "desc";
    }
    return "asc";
  }

  function extractSortKey(td, tr) {
    if (!td) return { empty: true, kind: "str", val: "" };
    if (td.dataset.sortValue !== undefined && td.dataset.sortValue !== "") {
      const sv = td.dataset.sortValue.trim();
      const num = Number(sv);
      if (Number.isFinite(num) && /^-?\d+(\.\d+)?$/.test(sv)) {
        return { empty: false, kind: "num", val: num };
      }
      return { empty: false, kind: "str", val: sv.toLowerCase() };
    }
    // If cell's primary value is a <select> (e.g. category picker), use selected option text
    const sel = td.querySelector("select");
    let raw = "";
    if (sel && sel.selectedOptions && sel.selectedOptions[0]) {
      raw = sel.selectedOptions[0].textContent || "";
    } else {
      raw = td.textContent || "";
    }
    raw = raw.replace(/\s+/g, " ").trim();
    const cleaned = _stripSortEmoji(raw);
    const low = cleaned.toLowerCase();
    if (!cleaned || cleaned === "—" || cleaned === "-" || cleaned === "·" || low === "brak" || low === "brak danych") {
      return { empty: true, kind: "str", val: "" };
    }

    // 1. Dates / timestamps (only when cell looks like a date/time, not prose)
    if (
      /\b\d{4}-\d{2}-\d{2}\b/.test(raw) ||
      /\b\d{1,2}\.\d{1,2}\.\d{4}\b/.test(raw) ||
      /^(dziś|dzisiaj|jutro|pojutrze|wczoraj|trwa\s+dziś|trwa\s+teraz)\b/i.test(cleaned)
    ) {
      const ms = parseAnyDateMs(raw);
      if (ms !== null && Number.isFinite(ms)) {
        return { empty: false, kind: "num", val: ms };
      }
    }

    // 2. Pantry / countdown urgency ("Po terminie (5 dn.)", "Kończy się dziś", "Za 3 dn.", "co 7 dn.")
    const overdueM = low.match(/po terminie\s*\((\d+)\s*dn/);
    if (overdueM) return { empty: false, kind: "num", val: -Number(overdueM[1]) };
    if (low.includes("kończy się dziś")) return { empty: false, kind: "num", val: 0 };
    const zaDnM = low.match(/^(?:~?\s*)?(?:za|co)\s+(\d+(?:[.,]\d+)?)\s*dn/);
    if (zaDnM) return { empty: false, kind: "num", val: Number(zaDnM[1].replace(",", ".")) };

    // 3. File sizes ("12.4 MB", "850 KB", "1,2 GB")
    const sizeM = cleaned.match(/^(\d+(?:[.,]\d+)?)\s*(b|kb|mb|gb|tb)\b/i);
    if (sizeM) {
      const mult = { b: 1, kb: 1024, mb: 1048576, gb: 1073741824, tb: 1099511627776 }[sizeM[2].toLowerCase()] || 1;
      return { empty: false, kind: "num", val: Number(sizeM[1].replace(",", ".")) * mult };
    }

    // 4. Durations ("350 ms", "14,2 s", "2,5 min")
    const durM = cleaned.match(/^(\d+(?:[.,]\d+)?)\s*(ms|s|sek|min|h)\b/i);
    if (durM) {
      const mult = { ms: 0.001, s: 1, sek: 1, min: 60, h: 3600 }[durM[2].toLowerCase()] || 1;
      return { empty: false, kind: "num", val: Number(durM[1].replace(",", ".")) * mult };
    }

    // 5. Leading Polish number / currency / percentage / count / score ("1 234,56 zł", "+0.82", "42×", "95%")
    const numM = cleaned.match(/^~?\s*([+-]?\d{1,3}(?:[\s\u00A0]\d{3})*(?:[.,]\d+)?|[+-]?\d+(?:[.,]\d+)?)\s*(zł|pln|eur|usd|gbp|chf|%|×|x\b|szt|kg|g|l|ml|wąt|wiad|poz|\/|\(|$)/i);
    if (numM) {
      const parsed = Number(numM[1].replace(/[\s\u00A0]/g, "").replace(",", "."));
      if (Number.isFinite(parsed)) {
        return { empty: false, kind: "num", val: parsed };
      }
    }

    // 6. Fallback: Polish case-insensitive natural text (without leading emojis)
    return { empty: false, kind: "str", val: cleaned.toLowerCase() };
  }

  function _compareSortKeys(ka, kb, dir) {
    if (ka.empty && kb.empty) return 0;
    if (ka.empty) return 1; // Always sink empty/"—" to bottom
    if (kb.empty) return -1;
    const mul = dir === "desc" ? -1 : 1;
    if (ka.kind === "num" && kb.kind === "num") {
      if (ka.val === kb.val) return 0;
      return (ka.val < kb.val ? -1 : 1) * mul;
    }
    const sa = ka.kind === "num" ? String(ka.val) : ka.val;
    const sb = kb.kind === "num" ? String(kb.val) : kb.val;
    return sa.localeCompare(sb, "pl", { numeric: true, sensitivity: "base" }) * mul;
  }

  const tableSortRegistry = new WeakMap();

  function attachTableSorting(tableOrTbody, opts) {
    const el = typeof tableOrTbody === "string" ? $id(tableOrTbody) : tableOrTbody;
    if (!el) return null;
    const tableEl = el.tagName === "TABLE" ? el : el.closest("table");
    const tbody = el.tagName === "TBODY" ? el : tableEl?.querySelector("tbody");
    const thead = tableEl?.querySelector("thead");
    if (!tableEl || !tbody || !thead) return null;

    if (tableSortRegistry.has(tableEl)) {
      const existing = tableSortRegistry.get(tableEl);
      if (opts) existing.updateOpts(opts);
      existing.decorateHeaders();
      return existing;
    }

    let cfg = { ...(opts || {}) };
    const sortState = {
      colIndex: -1, // DOM column index in current <tr>
      dataColIndex: -1, // 0-based index ignoring leading checkbox column
      dir: "", // "", "asc", "desc"
      label: "",
      mutatingHead: false,
    };
    let headObs = null;

    function getHeaderCells() {
      const row = thead.querySelector("tr");
      return row ? Array.from(row.children).filter((c) => c.tagName === "TH") : [];
    }

    function computeDataColIndex(ths, domIdx) {
      let dataIdx = 0;
      for (let i = 0; i < domIdx; i++) {
        const h = ths[i];
        if (!h || h.classList.contains("uni-chk-th") || h.querySelector("input[type='checkbox']")) continue;
        dataIdx += 1;
      }
      return dataIdx;
    }

    function updateHeaderIndicators() {
      const ths = getHeaderCells();
      ths.forEach((th, idx) => {
        if (!th.classList.contains("uni-sortable-th")) return;
        const dIdx = computeDataColIndex(ths, idx);
        const active = sortState.dir && sortState.dataColIndex === dIdx;
        th.classList.toggle("is-sort-asc", Boolean(active && sortState.dir === "asc"));
        th.classList.toggle("is-sort-desc", Boolean(active && sortState.dir === "desc"));
        th.setAttribute("aria-sort", active ? (sortState.dir === "asc" ? "ascending" : "descending") : "none");
        const ind = th.querySelector(".uni-sort-ind");
        if (ind) {
          ind.textContent = active ? (sortState.dir === "asc" ? "▲" : "▼") : "⇅";
        }
      });
    }

    function decorateHeaders() {
      if (sortState.mutatingHead) return;
      sortState.mutatingHead = true;
      try {
        const ths = getHeaderCells();
        ths.forEach((th) => {
          if (_isNonSortableTh(th)) {
            th.classList.remove("uni-sortable-th", "is-sort-asc", "is-sort-desc");
            th.removeAttribute("aria-sort");
            th.querySelector(".uni-sort-ind")?.remove();
            return;
          }
          if (!th.dataset.uniSortOrigLabel) {
            th.dataset.uniSortOrigLabel = (th.textContent || "").replace(/[⇅▲▼]/g, "").trim();
          }
          th.classList.add("uni-sortable-th");
          if (!th.title) th.title = `Kliknij, aby sortować po: ${th.dataset.uniSortOrigLabel}`;
          if (!th.querySelector(".uni-sort-ind")) {
            const sp = document.createElement("span");
            sp.className = "uni-sort-ind";
            sp.setAttribute("aria-hidden", "true");
            sp.textContent = "⇅";
            th.appendChild(sp);
          }
        });
        updateHeaderIndicators();
      } finally {
        if (headObs) headObs.takeRecords();
        sortState.mutatingHead = false;
      }
    }

    function isPlaceholderTr(tr) {
      if (!tr || tr.tagName !== "TR") return true;
      if (tr.classList.contains("cal-day-group-row")) return true;
      if (tr.cells.length === 0) return true;
      if (tr.cells.length === 1 && tr.cells[0].hasAttribute("colspan")) return true;
      return false;
    }

    function applyDomSort() {
      if (cfg.externalSort) return;
      const allRows = Array.from(tbody.querySelectorAll(":scope > tr"));
      if (!allRows.length) return;

      const groupRows = allRows.filter((r) => r.classList.contains("cal-day-group-row"));
      const dataRows = allRows.filter((r) => !isPlaceholderTr(r));
      if (!dataRows.length) return;

      // Stamp original order lazily so 3rd click restores exact initial order
      dataRows.forEach((r, idx) => {
        if (r._uniOrigOrder === undefined) r._uniOrigOrder = idx;
      });

      const ths = getHeaderCells();
      let targetDomIdx = sortState.colIndex;
      if (sortState.dataColIndex >= 0) {
        let seen = 0;
        for (let i = 0; i < ths.length; i++) {
          const h = ths[i];
          if (h.classList.contains("uni-chk-th") || h.querySelector("input[type='checkbox']")) continue;
          if (seen === sortState.dataColIndex) {
            targetDomIdx = i;
            break;
          }
          seen += 1;
        }
      }

      if (typeof cfg.onBeforeDomSort === "function") cfg.onBeforeDomSort();
      try {
        if (!sortState.dir || targetDomIdx < 0) {
          // Restore original order (and unhide calendar day-group rows if any)
          groupRows.forEach((g) => g.classList.remove("uni-sort-group-hidden"));
          if (groupRows.length) {
            // Re-sort all rows by original DOM stamp if available
            const sortedAll = allRows.slice().sort((a, b) => (a._uniFullOrigOrder ?? a._uniOrigOrder ?? 0) - (b._uniFullOrigOrder ?? b._uniOrigOrder ?? 0));
            const frag = document.createDocumentFragment();
            sortedAll.forEach((r) => frag.appendChild(r));
            tbody.appendChild(frag);
          } else {
            const sorted = dataRows.slice().sort((a, b) => (a._uniOrigOrder ?? 0) - (b._uniOrigOrder ?? 0));
            const frag = document.createDocumentFragment();
            sorted.forEach((r) => frag.appendChild(r));
            tbody.appendChild(frag);
          }
          return;
        }

        if (groupRows.length) {
          allRows.forEach((r, idx) => {
            if (r._uniFullOrigOrder === undefined) r._uniFullOrigOrder = idx;
          });
          groupRows.forEach((g) => g.classList.add("uni-sort-group-hidden"));
        }

        const keyed = dataRows.map((tr) => ({
          tr,
          key: extractSortKey(tr.cells[targetDomIdx], tr),
          orig: tr._uniOrigOrder ?? 0,
        }));
        keyed.sort((a, b) => {
          const cmp = _compareSortKeys(a.key, b.key, sortState.dir);
          return cmp !== 0 ? cmp : a.orig - b.orig;
        });
        const frag = document.createDocumentFragment();
        keyed.forEach((item) => frag.appendChild(item.tr));
        groupRows.forEach((g) => frag.appendChild(g));
        tbody.appendChild(frag);
      } finally {
        if (typeof cfg.onAfterDomSort === "function") cfg.onAfterDomSort();
      }
    }

    thead.addEventListener("click", (e) => {
      const th = e.target?.closest?.("th.uni-sortable-th");
      if (!th || !thead.contains(th)) return;
      if (e.target.closest("input, button, select, a")) return;
      const ths = getHeaderCells();
      const domIdx = ths.indexOf(th);
      if (domIdx < 0) return;
      const dataIdx = computeDataColIndex(ths, domIdx);
      const label = th.dataset.uniSortOrigLabel || (th.textContent || "").replace(/[⇅▲▼]/g, "").trim();
      const defDir = _defaultDirForHeader(label);
      const oppDir = defDir === "desc" ? "asc" : "desc";

      if (sortState.dataColIndex !== dataIdx) {
        sortState.colIndex = domIdx;
        sortState.dataColIndex = dataIdx;
        sortState.dir = defDir;
        sortState.label = label;
      } else if (sortState.dir === defDir) {
        sortState.dir = oppDir;
      } else if (sortState.dir === oppDir) {
        sortState.colIndex = -1;
        sortState.dataColIndex = -1;
        sortState.dir = "";
        sortState.label = "";
      } else {
        sortState.dir = defDir;
      }

      updateHeaderIndicators();
      if (cfg.externalSort) {
        tbody.dispatchEvent(
          new CustomEvent("uni:sortchange", {
            detail: {
              colIndex: sortState.colIndex,
              dataColIndex: sortState.dataColIndex,
              dir: sortState.dir,
              label: sortState.label,
            },
          })
        );
      } else {
        withLoading(tableEl, () => applyDomSort(), { label: "⏳ Sortowanie…", minMs: 140 });
      }
    });

    headObs = new MutationObserver(() => {
      if (!sortState.mutatingHead) decorateHeaders();
    });
    headObs.observe(thead, { childList: true, subtree: true });

    decorateHeaders();

    const handle = {
      table: tableEl,
      tbody,
      decorateHeaders,
      applyDomSort,
      getSort: () => ({ ...sortState }),
      setSortState: (dataColIndex, dir) => {
        sortState.dataColIndex = dataColIndex;
        sortState.dir = dir || "";
        updateHeaderIndicators();
      },
      clearSort: () => {
        sortState.colIndex = -1;
        sortState.dataColIndex = -1;
        sortState.dir = "";
        sortState.label = "";
        updateHeaderIndicators();
      },
      updateOpts: (nextOpts) => {
        cfg = { ...cfg, ...(nextOpts || {}) };
      },
    };
    tableSortRegistry.set(tableEl, handle);
    return handle;
  }

  function initAllTableSorting() {
    document.querySelectorAll("table").forEach((tbl) => {
      if (tbl.dataset.noSort === "1") return;
      if (!tbl.querySelector("thead") || !tbl.querySelector("tbody")) return;
      attachTableSorting(tbl);
    });
  }

  function initAllMultiFilters() {
    const FILTER_SPECS = [
      // Shopping & Pantry & Classifier & Analytics
      { id: "shop-filter-status", allLabel: "Wszystkie statusy", allValue: "all" },
      { id: "shop-filter-cat", allLabel: "Wszystkie kategorie", allValue: "all" },
      { id: "shop-filter-store", allLabel: "Wszystkie sklepy", allValue: "all" },
      { id: "shop-filter-scope", allLabel: "Wszystkie zakresy", allValue: "all" },
      { id: "pantry-filter-urgency", allLabel: "🌐 Wszystkie produkty", allValue: "all" },
      { id: "prod-clf-dict-src", allLabel: "Wszystkie źródła", allValue: "" },
      { id: "prod-clf-dict-cat", allLabel: "Wszystkie kategorie", allValue: "" },
      { id: "shop-an-group", allLabel: "Wszystkie grupy", allValue: "all" },
      { id: "shop-an-merchant", allLabel: "🏪 Wszystkie sklepy", allValue: "" },
      { id: "shop-an-scope", allLabel: "Wszystkie zakresy", allValue: "all" },
      // Expenses, Recurring & E-Receipts
      { id: "exp-filter-scope", allLabel: "Wszystkie zakresy", allValue: "all" },
      { id: "exp-basket-group", allLabel: "Wszystkie grupy", allValue: "all" },
      { id: "exp-basket-merchant", allLabel: "🏪 Wszystkie sklepy", allValue: "" },
      { id: "exp-single-filter-scope", allLabel: "Wszystkie zakresy", allValue: "all" },
      { id: "exp-filter-cat", allLabel: "Wszystkie kategorie", allValue: "all" },
      { id: "exp-filter-doc-type", allLabel: "Wszystkie dokumenty", allValue: "all" },
      { id: "exp-filter-payer", allLabel: "Wszyscy płatnicy", allValue: "all" },
      { id: "exp-filter-ben", allLabel: "Dotyczy: wszystko", allValue: "all" },
      { id: "exp-filter-source", allLabel: "Wszystkie źródła", allValue: "all" },
      { id: "rec-filter-payer", allLabel: "Wszyscy płatnicy", allValue: "all" },
      { id: "rec-filter-ben", allLabel: "Dotyczy: wszystko", allValue: "all" },
      { id: "rec-filter-type", allLabel: "Wszystkie opłaty", allValue: "all" },
      { id: "veh-filter-vehicle", allLabel: "🚗 Wszystkie pojazdy", allValue: "all" },
      { id: "veh-filter-type", allLabel: "Wszystkie typy kosztów", allValue: "all" },
      { id: "veh-filter-payer", allLabel: "Wszyscy płatnicy", allValue: "all" },
      { id: "veh-filter-scope", allLabel: "Wszystkie zakresy", allValue: "all" },
      { id: "er-filter-provider", allLabel: "Wszystkie sieci", allValue: "" },
      { id: "er-filter-status", allLabel: "Wszystkie statusy", allValue: "" },
      // Memory Inbox, Browser & KG
      { id: "inbox-f-scope", allLabel: "Wszystkie zakresy", allValue: "" },
      { id: "inbox-f-category", allLabel: "Wszystkie kategorie", allValue: "" },
      { id: "inbox-f-date-src", allLabel: "Wszystkie źródła daty", allValue: "" },
      { id: "browse-scope", allLabel: "Wszystkie zakresy", allValue: "" },
      { id: "browse-zone", allLabel: "Wszystkie strefy", allValue: "" },
      { id: "kg-filter-kind", allLabel: "Wszystkie typy", allValue: "" },
      // Persons, Contacts & Biometrics
      { id: "persons-relation-filter", allLabel: "Wszystkie relacje", allValue: "" },
      { id: "contacts-platform-filter", allLabel: "Wszystkie platformy", allValue: "" },
      { id: "bio-samples-person-filter", allLabel: "Wszyscy mówcy", allValue: "" },
      { id: "bio-l1-speaker-filter", allLabel: "Wszyscy mówcy", allValue: "all" },
      // Sentiment
      { id: "sent-platform", allLabel: "Wszystkie kanały", allValue: "" },
      { id: "sent-chat", allLabel: "Wszystkie czaty i strefy", allValue: "" },
      { id: "sent-speaker", allLabel: "Wszyscy mówcy / nadawcy", allValue: "" },
      { id: "sent-label", allLabel: "Wszystkie sentymenty", allValue: "" },
      { id: "sent-arc", allLabel: "Wszystkie przebiegi", allValue: "" },
      { id: "sent-override-filter", allLabel: "Wszystkie oceny", allValue: "" },
      { id: "sent-learn-filter-lbl", allLabel: "Wszystkie etykiety", allValue: "" },
      // Messengers (Scopes, Ignored, Backfill)
      { id: "chat-scopes-platform-filter", allLabel: "Wszystkie komunikatory", allValue: "" },
      { id: "chat-scopes-owner-filter", allLabel: "Wszystkie konta", allValue: "" },
      { id: "chat-scopes-scope-filter", allLabel: "Wszystkie zakresy", allValue: "" },
      { id: "chat-scopes-type-filter", allLabel: "Wszystkie typy", allValue: "all" },
      { id: "ignored-plat-filter", allLabel: "Wszystkie komunikatory", allValue: "" },
      { id: "ignored-type-filter", allLabel: "Wszystkie typy", allValue: "all" },
      { id: "bf-sel-type", allLabel: "Wszystkie typy", allValue: "all" },
      { id: "bf-sel-owner", allLabel: "Wszystkie konta", allValue: "" },
      { id: "bf-sel-group", allLabel: "Wszystkie grupy", allValue: "" },
      { id: "bf-sel-person", allLabel: "Wszystkie osoby (1:1)", allValue: "" },
      // Calendar & System Jobs & Domain Agents
      { id: "cal-ev-filter-cal", allLabel: "Wszystkie kalendarze", allValue: "" },
      { id: "cal-ev-filter-bucket", allLabel: "Wszystkie terminy", allValue: "" },
      { id: "cal-ev-filter-person", allLabel: "Wszyscy domownicy", allValue: "" },
      { id: "admin-jobs-hist-filter", allLabel: "Wszystkie statusy", allValue: "all" },
      { id: "admin-jobs-hist-model", allLabel: "Wszystkie modele", allValue: "all" },
      { id: "agent-prop-filter-agent", allLabel: "Wszyscy agenci", allValue: "" },
      { id: "agent-prop-filter-kind", allLabel: "Wszystkie typy", allValue: "" },
      { id: "agent-prop-filter-scope", allLabel: "Wszystkie zakresy", allValue: "" },
    ];
    for (const spec of FILTER_SPECS) {
      const el = $id(spec.id);
      if (el) enhanceMultiFilter(el, spec);
    }
    document.querySelectorAll("select[data-multi-filter]").forEach((el) => {
      enhanceMultiFilter(el, { allLabel: el.dataset.multiFilterAll || "🌐 Wszystkie" });
    });
  }

  // ---------------------------------------------------------------------------
  // UNIFIED TABLE / CARD-LIST ENHANCER (FILTER + PRESETS + LAZY + BULK BAR)
  // ---------------------------------------------------------------------------

  const enhancedRegistry = new Map();

  function enhanceList(cfg) {
    const container = $id(cfg.id);
    if (!container) return null;
    if (enhancedRegistry.has(cfg.id)) return enhancedRegistry.get(cfg.id);

    const isTable = container.tagName === "TBODY";
    const tableEl = isTable ? container.closest("table") : null;
    const mountAnchor = isTable ? (tableEl ? tableEl.closest(".table-wrap") || tableEl : container) : container;
    if (!mountAnchor || !mountAnchor.parentNode) return null;

    const actions = Array.isArray(cfg.actions) ? cfg.actions : [];
    const hasBulk = actions.length > 0;
    const useNativeCheckboxes = !!cfg.nativeCheckboxSelector;
    const showSearch = cfg.showSearch !== false;
    const showDatePresets = !!cfg.showDatePresets;
    const presets = cfg.futureDates ? FUTURE_DATE_PRESETS : DATE_PRESETS;
    const itemSelector = isTable ? ":scope > tr" : (cfg.itemSelector || ":scope > div");
    const externalFilter = !!cfg.externalFilter;
    const externalSort = !!cfg.externalSort;
    const lazyPageSize = cfg.lazyPageSize !== undefined ? Math.max(0, Number(cfg.lazyPageSize || 0)) : 40;

    const state = {
      selected: new Map(), // id -> itemData
      query: "",
      dateFrom: "",
      dateTo: "",
      activePreset: "all",
      busy: false,
      mutating: false,
      wasFiltered: false,
      lazyLimit: lazyPageSize || 0,
      firstItemSig: "",
    };

    // 1. Build unified toolbar (only if search, datePresets, or custom counter requested)
    let toolbarEl = null;
    let searchInput = null;
    let searchBtn = null;
    let dateFromEl = null;
    let dateToEl = null;
    let countPill = null;
    let resetBtn = null;

    const setUniSearchDirty = (dirty) => {
      if (!searchBtn) return;
      searchBtn.classList.toggle("btn-search-dirty", !!dirty);
      searchBtn.title = dirty
        ? "Masz niezastosowane zmiany filtrów — kliknij Szukaj"
        : "Zastosuj wpisane filtry";
    };

    if (showSearch || showDatePresets) {
      toolbarEl = document.createElement("div");
      toolbarEl.className = "uni-list-toolbar";
      toolbarEl.dataset.uniFor = cfg.id;

      const rowTop = document.createElement("div");
      rowTop.className = "uni-toolbar-row";

      if (showSearch) {
        searchInput = document.createElement("input");
        searchInput.type = "search";
        searchInput.className = "uni-search-input";
        searchInput.placeholder = cfg.searchPlaceholder || "🔎 Filtruj listę…";
        rowTop.appendChild(searchInput);
      }

      if (showDatePresets) {
        const lblFrom = document.createElement("label");
        lblFrom.className = "sent-date-lbl uni-date-lbl";
        lblFrom.innerHTML = '<span>Od:</span>';
        dateFromEl = document.createElement("input");
        dateFromEl.type = "date";
        dateFromEl.className = "select-sm";
        lblFrom.appendChild(dateFromEl);

        const lblTo = document.createElement("label");
        lblTo.className = "sent-date-lbl uni-date-lbl";
        lblTo.innerHTML = '<span>Do:</span>';
        dateToEl = document.createElement("input");
        dateToEl.type = "date";
        dateToEl.className = "select-sm";
        lblTo.appendChild(dateToEl);

        rowTop.appendChild(lblFrom);
        rowTop.appendChild(lblTo);
      }

      searchBtn = document.createElement("button");
      searchBtn.type = "button";
      searchBtn.className = "btn btn-primary btn-xs uni-search-btn";
      searchBtn.textContent = "🔎 Szukaj";
      searchBtn.title = "Zastosuj wpisane filtry";
      rowTop.appendChild(searchBtn);

      countPill = document.createElement("span");
      countPill.className = "pill pill-muted uni-count-pill";
      countPill.textContent = "0 pozycji";
      rowTop.appendChild(countPill);

      resetBtn = document.createElement("button");
      resetBtn.type = "button";
      resetBtn.className = "btn btn-ghost btn-xs hidden uni-reset-btn";
      resetBtn.textContent = "✖ Reset";
      rowTop.appendChild(resetBtn);

      toolbarEl.appendChild(rowTop);

      if (showDatePresets) {
        const strip = document.createElement("div");
        strip.className = "uni-preset-strip";
        strip.innerHTML =
          '<span class="muted-note uni-preset-lbl">Zakres dat:</span>' +
          presets
            .map(
              (p) =>
                `<button type="button" class="chip uni-preset-chip${p.key === "all" ? " is-active" : ""}" data-uni-preset="${_esc(p.key)}" title="${_esc(p.title || p.label)}">${_esc(p.label)}</button>`
            )
            .join("");
        toolbarEl.appendChild(strip);

        strip.addEventListener("click", (e) => {
          const btn = e.target.closest("[data-uni-preset]");
          if (!btn) return;
          const key = btn.getAttribute("data-uni-preset") || "all";
          state.activePreset = key;
          const b = presetToDateBounds(key);
          state.dateFrom = b.from;
          state.dateTo = b.to;
          if (searchInput) state.query = searchInput.value || "";
          if (dateFromEl) dateFromEl.value = b.from;
          if (dateToEl) dateToEl.value = b.to;
          setUniSearchDirty(false);
          strip.querySelectorAll("[data-uni-preset]").forEach((el) => {
            el.classList.toggle("is-active", el.getAttribute("data-uni-preset") === key);
          });
          if (lazyPageSize > 0) state.lazyLimit = lazyPageSize;
          withLoading(
            mountAnchor,
            () => {
              applyClientFilters();
              if (externalFilter) {
                container.dispatchEvent(new CustomEvent("uni:filterchange", { detail: { query: state.query, dateFrom: state.dateFrom, dateTo: state.dateTo, preset: state.activePreset } }));
              }
            },
            { buttons: [btn], isChip: true, label: "⏳ Filtrowanie…", minMs: 150 }
          );
        });
      }

      mountAnchor.parentNode.insertBefore(toolbarEl, mountAnchor);
      if (dateFromEl) enhanceLocaleDateInput(dateFromEl);
      if (dateToEl) enhanceLocaleDateInput(dateToEl);
    }

    // 2. Build unified sticky bulk action bar (if list has bulk actions)
    let bulkBarEl = null;
    let bulkCountEl = null;
    let bulkProgressEl = null;
    let bulkSelectAllEl = null;
    let bulkTargetSelEl = null;
    let bulkActionBtns = [];

    if (hasBulk) {
      bulkBarEl = document.createElement("div");
      bulkBarEl.className = "uni-bulk-bar hidden";
      bulkBarEl.dataset.uniBulkFor = cfg.id;

      const leftGroup = document.createElement("div");
      leftGroup.className = "uni-bulk-left";

      if (!isTable || !useNativeCheckboxes) {
        const selAllLbl = document.createElement("label");
        selAllLbl.className = "chk uni-bulk-selall-lbl";
        bulkSelectAllEl = document.createElement("input");
        bulkSelectAllEl.type = "checkbox";
        bulkSelectAllEl.className = "uni-bulk-selall";
        selAllLbl.appendChild(bulkSelectAllEl);
        selAllLbl.appendChild(document.createTextNode(" Zaznacz widoczne"));
        leftGroup.appendChild(selAllLbl);
      }

      bulkCountEl = document.createElement("span");
      bulkCountEl.className = "uni-bulk-count";
      bulkCountEl.innerHTML = 'Zaznaczono: <strong>0</strong>';
      leftGroup.appendChild(bulkCountEl);

      bulkProgressEl = document.createElement("span");
      bulkProgressEl.className = "pill pill-blue uni-progress-pill hidden";
      leftGroup.appendChild(bulkProgressEl);

      bulkBarEl.appendChild(leftGroup);

      const rightGroup = document.createElement("div");
      rightGroup.className = "uni-bulk-actions";

      if (cfg.targetPicker === "person") {
        bulkTargetSelEl = document.createElement("select");
        bulkTargetSelEl.className = "select-sm uni-target-select";
        bulkTargetSelEl.title = cfg.targetPickerTitle || "Wybierz docelową osobę z katalogu";
        populatePersonSelect(bulkTargetSelEl, cfg.targetPickerPlaceholder || "Wybierz osobę…");
        rightGroup.appendChild(bulkTargetSelEl);
      } else if (cfg.targetPicker === "purchase_category") {
        bulkTargetSelEl = document.createElement("select");
        bulkTargetSelEl.className = "select-sm uni-target-select";
        bulkTargetSelEl.title = cfg.targetPickerTitle || "Wybierz docelową kategorię produktu";
        bulkTargetSelEl.innerHTML = '<option value="">Wybierz kategorię…</option>';
        rightGroup.appendChild(bulkTargetSelEl);
      } else if (cfg.targetPicker === "pantry_pattern") {
        bulkTargetSelEl = document.createElement("select");
        bulkTargetSelEl.className = "select-sm uni-target-select";
        bulkTargetSelEl.title = cfg.targetPickerTitle || "Wybierz typ zakupu (cykliczny / rzadki / jednorazowy)";
        bulkTargetSelEl.innerHTML = [
          '<option value="auto">✨ Auto (z historii)</option>',
          '<option value="recurring">🔄 Cykliczny</option>',
          '<option value="rare">🗓️ Rzadki / okazjonalny</option>',
          '<option value="one_off">🎯 Jednorazowy</option>',
        ].join("");
        rightGroup.appendChild(bulkTargetSelEl);
      }

      for (const act of actions) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = `btn ${act.variant || "btn-secondary"} btn-xs uni-bulk-btn`;
        btn.textContent = act.label;
        if (act.title) btn.title = act.title;
        if (act.key) btn.dataset.uniBulkAction = act.key;
        btn.addEventListener("click", () => executeBulkAction(act));
        rightGroup.appendChild(btn);
        bulkActionBtns.push({ btn, act });
      }

      const clearBtn = document.createElement("button");
      clearBtn.type = "button";
      clearBtn.className = "btn btn-ghost btn-xs uni-bulk-clear";
      clearBtn.textContent = "Odznacz";
      clearBtn.addEventListener("click", () => clearSelection());
      rightGroup.appendChild(clearBtn);

      bulkBarEl.appendChild(rightGroup);
      mountAnchor.parentNode.insertBefore(bulkBarEl, mountAnchor);
    }

    // 2b. Build progressive lazy-loading footer (for built-in client lazy windowing)
    let lazyFooterEl = null;
    let lazyInfoEl = null;
    let lazyBtnMore = null;
    let lazyBtnAll = null;

    if (lazyPageSize > 0 && !externalFilter) {
      lazyFooterEl = document.createElement("div");
      lazyFooterEl.className = "uni-lazy-footer hidden";
      lazyFooterEl.dataset.uniLazyFor = cfg.id;

      lazyInfoEl = document.createElement("span");
      lazyInfoEl.className = "muted-note";

      const lazyBtns = document.createElement("div");
      lazyBtns.className = "btn-row";
      lazyBtns.style.gap = "6px";

      lazyBtnMore = document.createElement("button");
      lazyBtnMore.type = "button";
      lazyBtnMore.className = "btn btn-secondary btn-xs";
      lazyBtnMore.addEventListener("click", () => {
        state.lazyLimit += lazyPageSize;
        applyClientFilters();
      });

      lazyBtnAll = document.createElement("button");
      lazyBtnAll.type = "button";
      lazyBtnAll.className = "btn btn-ghost btn-xs";
      lazyBtnAll.addEventListener("click", () => {
        state.lazyLimit = Number.MAX_SAFE_INTEGER;
        applyClientFilters();
      });

      lazyBtns.appendChild(lazyBtnMore);
      lazyBtns.appendChild(lazyBtnAll);
      lazyFooterEl.appendChild(lazyInfoEl);
      lazyFooterEl.appendChild(lazyBtns);

      mountAnchor.parentNode.insertBefore(lazyFooterEl, mountAnchor.nextSibling);
      observeLoadMore(lazyFooterEl, () => {
        if (!lazyFooterEl.classList.contains("hidden")) {
          state.lazyLimit += lazyPageSize;
          applyClientFilters();
        }
      }, { rootMargin: "220px 0px" });
    }

    // 3. Helper: detect real item vs empty/placeholder row
    function isEmptyPlaceholder(el) {
      if (isTable) {
        if (el.cells.length === 0) return true;
        if (el.cells.length === 1 && el.cells[0].hasAttribute("colspan")) return true;
        if (el.cells.length === 1 && el.cells[0].classList.contains("muted-note")) return true;
      } else {
        if (el.classList.contains("muted-note")) return true;
      }
      return false;
    }

    function getItemNodes() {
      return Array.from(container.querySelectorAll(itemSelector));
    }

    function getRowIdAndData(el, idx) {
      if (isEmptyPlaceholder(el)) return null;
      if (typeof cfg.extractItem === "function") {
        const data = cfg.extractItem(el, idx);
        if (!data || data.id == null || data.id === "") return null;
        return { id: String(data.id), data };
      }
      const id = el.dataset.uniItemId || String(idx);
      return { id, data: { id, el } };
    }

    function getDateMs(el) {
      if (typeof cfg.extractDateMs === "function") {
        return cfg.extractDateMs(el);
      }
      if (el.dataset && el.dataset.calDate) {
        const parsed = parseAnyDateMs(el.dataset.calDate);
        if (parsed !== null) return parsed;
      }
      if (isTable && typeof cfg.dateCol === "number") {
        const offset = hasBulk && !useNativeCheckboxes && el.querySelector(":scope > td.uni-chk-td") ? 1 : 0;
        const cell = el.cells[cfg.dateCol + offset];
        return cell ? parseAnyDateMs(cell.textContent) : null;
      }
      return parseAnyDateMs(el.textContent);
    }

    function getDateEndMs(el) {
      if (el.dataset && el.dataset.calEnd) {
        return parseAnyDateMs(el.dataset.calEnd);
      }
      return null;
    }

    // 4. Ensure table header checkbox column (idempotent, survives thead rewrites!)
    let headChkEl = null;
    let obs = null;
    let theadObs = null;

    function flushSelfMutations() {
      if (obs) obs.takeRecords();
      if (theadObs) theadObs.takeRecords();
    }

    function ensureHeaderCheckbox() {
      if (!isTable || !hasBulk || useNativeCheckboxes || !tableEl) return;
      const thead = tableEl.querySelector("thead");
      if (!thead) return;
      const tr = thead.querySelector("tr");
      if (!tr) return;
      const existing = tr.querySelector(":scope > th.uni-chk-th");
      if (existing) {
        headChkEl = existing.querySelector("input[type=checkbox]");
        return;
      }
      const prevMut = state.mutating;
      state.mutating = true;
      try {
        const th = document.createElement("th");
        th.className = "uni-chk-th";
        th.style.width = "30px";
        const inp = document.createElement("input");
        inp.type = "checkbox";
        inp.className = "uni-chk-all";
        inp.title = "Zaznacz / odznacz wszystkie widoczne pozycje";
        inp.addEventListener("change", () => toggleSelectAllVisible(inp.checked));
        th.appendChild(inp);
        tr.insertBefore(th, tr.firstChild);
        headChkEl = inp;
      } finally {
        flushSelfMutations();
        state.mutating = prevMut;
      }
    }

    // 5. Sync row checkboxes & colspan adjustments
    function syncRows() {
      if (state.mutating) return;
      state.mutating = true;
      try {
        ensureHeaderCheckbox();
        if (bulkTargetSelEl && cfg.targetPicker === "person") {
          populatePersonSelect(bulkTargetSelEl, cfg.targetPickerPlaceholder || "Wybierz osobę…");
        }

        const nodes = getItemNodes();
        const presentIds = new Set();

        nodes.forEach((el, idx) => {
          if (isEmptyPlaceholder(el)) {
            if (isTable && hasBulk && !useNativeCheckboxes && el.cells[0] && el.cells[0].hasAttribute("colspan")) {
              const td = el.cells[0];
              if (!td.dataset.uniColspanAdjusted) {
                td.setAttribute("colspan", String(Number(td.getAttribute("colspan") || 1) + 1));
                td.dataset.uniColspanAdjusted = "1";
              }
            }
            return;
          }

          const info = getRowIdAndData(el, idx);
          if (!info) {
            // Non-actionable row inside an actionable table (e.g., calendar row inside reminders table)
            if (isTable && hasBulk && !useNativeCheckboxes && !el.querySelector(":scope > td.uni-chk-td")) {
              const td = document.createElement("td");
              td.className = "uni-chk-td";
              td.innerHTML = '<span class="muted-note" title="Ten wiersz nie obsługuje akcji zbiorczych">·</span>';
              el.insertBefore(td, el.firstChild);
            }
            return;
          }

          presentIds.add(info.id);
          el.dataset.uniItemId = info.id;
          el._uniData = info.data;

          if (!hasBulk) return;

          if (useNativeCheckboxes) {
            const cb = el.querySelector(cfg.nativeCheckboxSelector);
            if (cb) {
              if (cb.checked) state.selected.set(info.id, info.data);
              else state.selected.delete(info.id);
              el.classList.toggle("uni-row-selected", !!cb.checked);
            }
          } else if (isTable) {
            let td = el.querySelector(":scope > td.uni-chk-td");
            if (!td) {
              td = document.createElement("td");
              td.className = "uni-chk-td";
              const cb = document.createElement("input");
              cb.type = "checkbox";
              cb.className = "uni-row-chk";
              cb.value = info.id;
              td.appendChild(cb);
              el.insertBefore(td, el.firstChild);
            }
            const cb = td.querySelector(".uni-row-chk");
            if (cb) {
              cb.value = info.id;
              const isSel = state.selected.has(info.id);
              cb.checked = isSel;
              if (isSel) state.selected.set(info.id, info.data);
              el.classList.toggle("uni-row-selected", isSel);
            }
          } else {
            // Card list item
            el.classList.add("uni-card-item");
            let wrap = el.querySelector(":scope > .uni-card-chk-wrap");
            if (!wrap) {
              wrap = document.createElement("label");
              wrap.className = "uni-card-chk-wrap";
              wrap.title = "Zaznacz do akcji zbiorczej (Shift+klik zaznacza zakres)";
              const cb = document.createElement("input");
              cb.type = "checkbox";
              cb.className = "uni-row-chk";
              cb.value = info.id;
              wrap.appendChild(cb);
              el.insertBefore(wrap, el.firstChild);
            }
            const cb = wrap.querySelector(".uni-row-chk");
            if (cb) {
              cb.value = info.id;
              const isSel = state.selected.has(info.id);
              cb.checked = isSel;
              if (isSel) state.selected.set(info.id, info.data);
              el.classList.toggle("uni-row-selected", isSel);
            }
          }
        });

        // Prune selected IDs that are no longer in the DOM
        for (const id of Array.from(state.selected.keys())) {
          if (!presentIds.has(id)) state.selected.delete(id);
        }

        // Reset lazy window only when the dataset itself changes (not on in-place edits)
        if (lazyPageSize > 0 && !externalFilter) {
          const firstReal = nodes.find((n) => !isEmptyPlaceholder(n));
          const sig = firstReal ? `${firstReal.dataset.uniItemId || ""}|${nodes.length}` : "0";
          if (sig !== state.firstItemSig && state.firstItemSig !== "") {
            const prevFirstId = state.firstItemSig.split("|")[0];
            const nextFirstId = firstReal ? (firstReal.dataset.uniItemId || "") : "";
            if (prevFirstId !== nextFirstId || nodes.length < Number(state.firstItemSig.split("|")[1] || 0)) {
              state.lazyLimit = lazyPageSize;
            }
          }
          state.firstItemSig = sig;
        }
      } finally {
        flushSelfMutations();
        state.mutating = false;
      }

      applyClientFilters();
      updateBulkBar();
    }

    // 6. Client-side live search + date-range filtering + progressive lazy window
    function setExternalCount(shown, matched, total) {
      const hasFilter = !!(state.query || state.dateFrom || state.dateTo);
      if (countPill) {
        const nextText =
          shown < matched
            ? `${shown} / ${matched}${hasFilter && matched !== total ? ` (z ${total})` : ""}`
            : hasFilter
            ? `${matched} / ${total}`
            : `${total} poz.`;
        const nextCls = `pill ${hasFilter ? (matched > 0 ? "pill-blue" : "pill-warn") : "pill-muted"} uni-count-pill`;
        if (countPill.textContent !== nextText) countPill.textContent = nextText;
        if (countPill.className !== nextCls) countPill.className = nextCls;
      }
      if (resetBtn) {
        resetBtn.classList.toggle("hidden", !hasFilter);
      }
    }

    function applyClientFilters() {
      const q = (state.query || "").trim().toLowerCase();
      const fromStr = state.dateFrom || "";
      const toStr = state.dateTo || "";
      const hasFilter = !!(q || fromStr || toStr);
      if (externalFilter) {
        if (resetBtn) resetBtn.classList.toggle("hidden", !hasFilter);
        syncSelectAllState();
        return;
      }
      const nodes = getItemNodes();
      let total = 0;
      let visible = 0;
      let shown = 0;
      const limit = lazyPageSize > 0 ? state.lazyLimit : Number.MAX_SAFE_INTEGER;

      if (!hasFilter && !state.wasFiltered && lazyPageSize <= 0) {
        for (const el of nodes) {
          if (isEmptyPlaceholder(el)) continue;
          total += 1;
        }
        visible = total;
        shown = total;
      } else {
        for (const el of nodes) {
          if (isEmptyPlaceholder(el)) continue;
          total += 1;
          let show = true;
          if (q) {
            let hay = el._uniSearchText;
            if (hay === undefined) {
              hay = (el.textContent || "").toLowerCase();
              el._uniSearchText = hay;
            }
            if (!hay.includes(q)) show = false;
          }
          if (show && (fromStr || toStr)) {
            let ms = el._uniDateMs;
            if (ms === undefined) {
              ms = getDateMs(el);
              el._uniDateMs = ms;
            }
            let endMs = el._uniDateEndMs;
            if (endMs === undefined) {
              endMs = getDateEndMs(el);
              el._uniDateEndMs = endMs;
            }
            if (!matchesDateFilter(ms, fromStr, toStr, endMs)) show = false;
          }
          if (el.classList.contains("uni-row-hidden") !== !show) {
            el.classList.toggle("uni-row-hidden", !show);
          }
          if (show) {
            visible += 1;
            const lazyHide = shown >= limit;
            if (el.classList.contains("uni-lazy-hidden") !== lazyHide) {
              el.classList.toggle("uni-lazy-hidden", lazyHide);
            }
            if (!lazyHide) shown += 1;
          } else if (el.classList.contains("uni-lazy-hidden")) {
            el.classList.remove("uni-lazy-hidden");
          }
        }
      }
      // Show/hide day-group header rows based on whether any following row in the group is visible
      let curHeader = null;
      let curHasVisible = false;
      for (const el of nodes) {
        if (el.classList.contains("cal-day-group-row")) {
          if (curHeader) {
            const shouldHide = !curHasVisible;
            if (curHeader.classList.contains("uni-row-hidden") !== shouldHide) {
              curHeader.classList.toggle("uni-row-hidden", shouldHide);
            }
          }
          curHeader = el;
          curHasVisible = false;
        } else if (!isEmptyPlaceholder(el)) {
          if (!el.classList.contains("uni-row-hidden") && !el.classList.contains("uni-lazy-hidden")) {
            curHasVisible = true;
          }
        }
      }
      if (curHeader) {
        const shouldHide = !curHasVisible;
        if (curHeader.classList.contains("uni-row-hidden") !== shouldHide) {
          curHeader.classList.toggle("uni-row-hidden", shouldHide);
        }
      }
      state.wasFiltered = hasFilter;

      if (lazyFooterEl) {
        const remaining = Math.max(0, visible - shown);
        if (remaining > 0) {
          lazyFooterEl.classList.remove("hidden");
          if (lazyInfoEl) lazyInfoEl.textContent = `Wyświetlono ${shown} z ${visible} pozycji (przewiń, aby doładować kolejne)`;
          if (lazyBtnMore) lazyBtnMore.textContent = `⬇ Załaduj kolejne ${Math.min(lazyPageSize, remaining)}`;
          if (lazyBtnAll) lazyBtnAll.textContent = `Pokaż wszystkie (${visible})`;
        } else {
          lazyFooterEl.classList.add("hidden");
        }
      }

      if (countPill) {
        const nextText =
          shown < visible
            ? `${shown} / ${visible}${hasFilter ? ` (z ${total})` : ""}`
            : hasFilter
            ? `${visible} / ${total}`
            : `${total} poz.`;
        const nextCls = `pill ${hasFilter ? (visible > 0 ? "pill-blue" : "pill-warn") : "pill-muted"} uni-count-pill`;
        if (countPill.textContent !== nextText) countPill.textContent = nextText;
        if (countPill.className !== nextCls) countPill.className = nextCls;
      }
      if (resetBtn) {
        resetBtn.classList.toggle("hidden", !hasFilter);
      }
      syncSelectAllState();
    }

    // 7. Selection management
    function getVisibleCheckboxes() {
      const sel = useNativeCheckboxes ? cfg.nativeCheckboxSelector : ".uni-row-chk";
      return Array.from(container.querySelectorAll(sel)).filter((cb) => {
        if (cb.disabled) return false;
        const row = cb.closest("tr, .uni-card-item");
        return !row || (!row.classList.contains("uni-row-hidden") && !row.classList.contains("uni-lazy-hidden"));
      });
    }

    function syncSelectAllState() {
      if (!hasBulk) return;
      const vis = getVisibleCheckboxes();
      const checkedCnt = vis.filter((c) => c.checked).length;
      const allOn = vis.length > 0 && checkedCnt === vis.length;
      const partial = checkedCnt > 0 && checkedCnt < vis.length;
      if (headChkEl) {
        headChkEl.checked = allOn;
        headChkEl.indeterminate = partial;
      }
      if (bulkSelectAllEl) {
        bulkSelectAllEl.checked = allOn;
        bulkSelectAllEl.indeterminate = partial;
      }
    }

    function toggleSelectAllVisible(checked) {
      const vis = getVisibleCheckboxes();
      for (const cb of vis) {
        cb.checked = !!checked;
        const row = cb.closest("tr, .uni-card-item");
        const id = (row && row.dataset.uniItemId) || cb.value;
        if (checked) {
          state.selected.set(String(id), (row && row._uniData) || { id: String(id), el: row });
        } else {
          state.selected.delete(String(id));
        }
        if (row) row.classList.toggle("uni-row-selected", !!checked);
        if (useNativeCheckboxes) {
          cb.dispatchEvent(new Event("change", { bubbles: true }));
        }
      }
      updateBulkBar();
    }

    function clearSelection() {
      state.selected.clear();
      const sel = useNativeCheckboxes ? cfg.nativeCheckboxSelector : ".uni-row-chk";
      container.querySelectorAll(sel).forEach((cb) => {
        if (cb.checked) {
          cb.checked = false;
          if (useNativeCheckboxes) cb.dispatchEvent(new Event("change", { bubbles: true }));
        }
        const row = cb.closest("tr, .uni-card-item");
        if (row) row.classList.remove("uni-row-selected");
      });
      updateBulkBar();
    }

    function updateBulkBar() {
      if (!hasBulk || !bulkBarEl) return;
      const items = Array.from(state.selected.values());
      const n = items.length;
      bulkBarEl.classList.toggle("hidden", n === 0);
      if (n > 0 && bulkTargetSelEl && cfg.targetPicker === "purchase_category") {
        const cats = (window.AlfredLedger && window.AlfredLedger.getPurchaseCategories && window.AlfredLedger.getPurchaseCategories()) || [];
        const sig = cats.map((c) => c.id).join(",");
        if (cats.length && bulkTargetSelEl.dataset.uniCatSig !== sig) {
          const prev = bulkTargetSelEl.value || "";
          bulkTargetSelEl.dataset.uniCatSig = sig;
          bulkTargetSelEl.innerHTML =
            '<option value="">Wybierz kategorię…</option>' +
            cats.map((c) => `<option value="${_esc(c.id)}">${c.icon || ""} ${_esc(c.label)}</option>`).join("");
          if (prev && cats.some((c) => c.id === prev)) bulkTargetSelEl.value = prev;
        }
      }
      if (bulkCountEl) {
        bulkCountEl.innerHTML = `Zaznaczono: <strong>${n}</strong>`;
      }
      for (const { btn, act } of bulkActionBtns) {
        if (typeof act.isVisible === "function") {
          btn.classList.toggle("hidden", !act.isVisible(items));
        }
        const minN = act.minItems || 1;
        btn.disabled = state.busy || n < minN;
      }
      syncSelectAllState();
    }

    async function executeBulkAction(act) {
      if (state.busy) return;
      const items = Array.from(state.selected.values());
      if (!items.length) return;
      const targetValue = bulkTargetSelEl ? bulkTargetSelEl.value : "";
      if (act.requireTarget && !targetValue) {
        _toast(act.requireTargetMsg || "Wybierz najpierw cel z listy obok przycisków", true);
        if (bulkTargetSelEl) bulkTargetSelEl.focus();
        return;
      }
      if (act.confirm) {
        const msg = typeof act.confirm === "function" ? act.confirm(items, targetValue) : act.confirm;
        if (msg && !window.confirm(msg)) return;
      }
      state.busy = true;
      updateBulkBar();
      try {
        await act.run(items, {
          targetValue,
          progressEl: bulkProgressEl,
          clearSelection,
          runBatch: (arr, fn, bOpts) =>
            runBatch(arr, fn, { progressEl: bulkProgressEl, ...(bOpts || {}) }),
        });
        if (!act.keepSelection) clearSelection();
      } catch (err) {
        _toast(err && err.message ? err.message : String(err), true);
      } finally {
        state.busy = false;
        if (bulkProgressEl) bulkProgressEl.classList.add("hidden");
        updateBulkBar();
      }
    }

    // 8. Wire DOM events (explicit "Szukaj" commit — input/date changes only mark dirty)
    const emitExternalFilter = () => {
      if (externalFilter) {
        container.dispatchEvent(new CustomEvent("uni:filterchange", { detail: { query: state.query, dateFrom: state.dateFrom, dateTo: state.dateTo, preset: state.activePreset } }));
      }
    };
    const commitUniToolbarFilters = () => {
      state.query = searchInput ? (searchInput.value || "") : "";
      state.dateFrom = dateFromEl ? (dateFromEl.value || "") : "";
      state.dateTo = dateToEl ? (dateToEl.value || "") : "";
      if (dateFromEl || dateToEl) {
        state.activePreset = !state.dateFrom && !state.dateTo ? "all" : "";
        if (toolbarEl) {
          toolbarEl.querySelectorAll("[data-uni-preset]").forEach((el) => {
            el.classList.toggle("is-active", el.getAttribute("data-uni-preset") === state.activePreset);
          });
        }
      }
      setUniSearchDirty(false);
      if (lazyPageSize > 0) state.lazyLimit = lazyPageSize;
      withLoading(
        mountAnchor,
        () => {
          applyClientFilters();
          emitExternalFilter();
        },
        { buttons: searchBtn ? [searchBtn] : [], label: "⏳ Wyszukiwanie…", minMs: 160 }
      );
    };
    if (searchBtn) {
      searchBtn.addEventListener("click", commitUniToolbarFilters);
    }
    if (searchInput) {
      searchInput.addEventListener("input", () => setUniSearchDirty(true));
      searchInput.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          commitUniToolbarFilters();
        }
      });
    }
    if (dateFromEl) {
      dateFromEl.addEventListener("change", () => setUniSearchDirty(true));
      dateFromEl.addEventListener("uni:dateenter", commitUniToolbarFilters);
    }
    if (dateToEl) {
      dateToEl.addEventListener("change", () => setUniSearchDirty(true));
      dateToEl.addEventListener("uni:dateenter", commitUniToolbarFilters);
    }
    if (resetBtn) {
      resetBtn.addEventListener("click", () => {
        state.query = "";
        state.dateFrom = "";
        state.dateTo = "";
        state.activePreset = "all";
        if (searchInput) searchInput.value = "";
        if (dateFromEl) dateFromEl.value = "";
        if (dateToEl) dateToEl.value = "";
        setUniSearchDirty(false);
        if (toolbarEl) {
          toolbarEl.querySelectorAll("[data-uni-preset]").forEach((el) => {
            el.classList.toggle("is-active", el.getAttribute("data-uni-preset") === "all");
          });
        }
        if (lazyPageSize > 0) state.lazyLimit = lazyPageSize;
        withLoading(
          mountAnchor,
          () => {
            applyClientFilters();
            emitExternalFilter();
          },
          { label: "⏳ Resetowanie…", minMs: 140 }
        );
      });
    }
    if (bulkSelectAllEl) {
      bulkSelectAllEl.addEventListener("change", () => toggleSelectAllVisible(bulkSelectAllEl.checked));
    }

    if (hasBulk) {
      const cbSel = useNativeCheckboxes ? cfg.nativeCheckboxSelector : ".uni-row-chk";
      container.addEventListener("change", (e) => {
        const cb = e.target && e.target.closest ? e.target.closest(cbSel) : null;
        if (!cb) return;
        const row = cb.closest("tr, .uni-card-item");
        const id = (row && row.dataset.uniItemId) || cb.value;
        if (cb.checked) {
          state.selected.set(String(id), (row && row._uniData) || { id: String(id), el: row });
        } else {
          state.selected.delete(String(id));
        }
        if (row) row.classList.toggle("uni-row-selected", cb.checked);
        updateBulkBar();
      });

      wireShiftSelect(container, cbSel, (changed, isOn) => {
        for (const cb of changed) {
          const row = cb.closest("tr, .uni-card-item");
          const id = (row && row.dataset.uniItemId) || cb.value;
          if (isOn) {
            state.selected.set(String(id), (row && row._uniData) || { id: String(id), el: row });
          } else {
            state.selected.delete(String(id));
          }
          if (row) row.classList.toggle("uni-row-selected", isOn);
          if (useNativeCheckboxes) {
            cb.dispatchEvent(new Event("change", { bubbles: true }));
          }
        }
        updateBulkBar();
      });
    }

    // 9. Observe dynamic re-renders of tbody / list (and thead if requested)
    let sortHandle = null;
    if (isTable && tableEl) {
      sortHandle = attachTableSorting(tableEl, {
        externalSort,
        onBeforeDomSort: () => {
          state.mutating = true;
        },
        onAfterDomSort: () => {
          flushSelfMutations();
          state.mutating = false;
          if (lazyPageSize > 0) state.lazyLimit = lazyPageSize;
          applyClientFilters();
        },
      });
    }

    let syncTimer = null;
    const scheduleSync = () => {
      if (state.mutating) return;
      if (syncTimer) return;
      syncTimer = requestAnimationFrame(() => {
        syncTimer = null;
        syncRows();
        if (sortHandle && !externalSort && sortHandle.getSort().dir) {
          sortHandle.applyDomSort();
        }
      });
    };

    obs = new MutationObserver(scheduleSync);
    obs.observe(container, { childList: true });

    if (isTable && cfg.observeThead && tableEl) {
      const thead = tableEl.querySelector("thead");
      if (thead) {
        theadObs = new MutationObserver(scheduleSync);
        theadObs.observe(thead, { childList: true, subtree: true });
      }
    }

    // Initial pass
    syncRows();

    const handle = {
      id: cfg.id,
      sync: syncRows,
      clearSelection,
      applyFilters: applyClientFilters,
      getFilter: () => ({ query: state.query, dateFrom: state.dateFrom, dateTo: state.dateTo, preset: state.activePreset }),
      getSort: () => (sortHandle ? sortHandle.getSort() : { colIndex: -1, dataColIndex: -1, dir: "", label: "" }),
      sortHandle,
      setExternalCount,
      getSelected: () => Array.from(state.selected.values()),
    };
    enhancedRegistry.set(cfg.id, handle);
    return handle;
  }

  // ---------------------------------------------------------------------------
  // BOOTSTRAP ALL 27 LISTS ACROSS ALL 9 ADMIN TABS
  // ---------------------------------------------------------------------------

  function initAllAdminLists() {
    const B = () => window.AlfredBridge || {};
    const E = () => window.AlfredExt || {};
    const W = () => window.AlfredWorkspace || {};

    // =========================================================================
    // A. SERVER-BACKED LISTS WITH UNIFIED DATE PRESETS & SHIFT+CLICK
    // =========================================================================

    // 1. Memory Browser (#browse-tbody) — server date presets + Shift+Click
    attachServerDatePresets({
      container: "browse-date-presets",
      fromInput: "browse-date-from",
      toInput: "browse-date-to",
      target: "#browse-tbody",
      presets: DATE_PRESETS,
      onApply: () => B().loadMemoryBrowse && B().loadMemoryBrowse().catch((e) => _toast(e.message, true)),
    });
    const browseTbody = $id("browse-tbody");
    if (browseTbody) {
      wireShiftSelect(browseTbody, ".browse-row-chk", (changed) => {
        for (const cb of changed) cb.dispatchEvent(new Event("change", { bubbles: true }));
      });
    }

    // 2. Knowledge Inbox Unconfirmed L3 (#inbox-unconf-list) — Shift+Click
    const inboxUnconf = $id("inbox-unconf-list");
    if (inboxUnconf) {
      wireShiftSelect(inboxUnconf, ".inbox-fact-chk", (changed) => {
        for (const cb of changed) cb.dispatchEvent(new Event("change", { bubbles: true }));
      });
    }

    // 3. Biometrics Post-Factum L1 (#bio-l1-tbody) — server date presets + Shift+Click
    attachServerDatePresets({
      container: "bio-l1-date-presets",
      fromInput: "bio-l1-date-from",
      toInput: "bio-l1-date-to",
      target: "#bio-l1-tbody",
      presets: DATE_PRESETS,
      onApply: () => B().loadBiometricsL1Attribution && B().loadBiometricsL1Attribution().catch((e) => _toast(e.message, true)),
    });
    const bioL1Tbody = $id("bio-l1-tbody");
    if (bioL1Tbody) {
      wireShiftSelect(bioL1Tbody, ".bio-l1-chk", (changed) => {
        for (const cb of changed) cb.dispatchEvent(new Event("change", { bubbles: true }));
      });
    }

    // 4. Sentiment Search & Threads (#sent-items-tbody) — server date presets + bulk override
    const sentPresetsHandle = attachServerDatePresets({
      container: "sent-date-presets",
      fromInput: "sent-date-from",
      toInput: "sent-date-to",
      target: "#sent-items-tbody",
      presets: DATE_PRESETS,
      onApply: (key) => {
        const daysSel = $id("sent-days");
        if (daysSel) {
          if (key === "all") daysSel.value = "0";
          else if (key === "last_1") daysSel.value = "1";
          else if (key === "last_7") daysSel.value = "7";
          else if (key === "last_30") daysSel.value = "30";
        }
        if (B().triggerSentimentFilterUpdate) B().triggerSentimentFilterUpdate();
      },
    });
    const sentResetBtn = $id("btn-sent-reset-filters");
    if (sentResetBtn && sentPresetsHandle) {
      sentResetBtn.addEventListener("click", () => sentPresetsHandle.setActiveChip("all"));
    }

    enhanceList({
      id: "sent-items-tbody",
      showSearch: false,
      showDatePresets: false,
      externalSort: true,
      lazyPageSize: 0,
      observeThead: true,
      extractItem: (tr) => {
        const thBtn = tr.querySelector("[data-sent-quick-thread]");
        if (thBtn) {
          const tkey = thBtn.getAttribute("data-sent-quick-thread") || "";
          return tkey ? { id: `thread:${tkey}`, target: "thread", thread_key: tkey } : null;
        }
        const recBtn = tr.querySelector("[data-sent-quick-record]");
        if (recBtn) {
          const sid = Number(recBtn.getAttribute("data-sent-quick-record") || 0);
          return sid ? { id: `record:${sid}`, target: "record", sentiment_id: sid } : null;
        }
        return null;
      },
      actions: [
        {
          key: "sent_positive",
          label: "😊 Pozytywne",
          variant: "btn-primary",
          run: async (items) => bulkSentimentAction(items, "positive", false),
        },
        {
          key: "sent_neutral",
          label: "⚖️ Neutralne",
          variant: "btn-secondary",
          run: async (items) => bulkSentimentAction(items, "neutral", false),
        },
        {
          key: "sent_negative",
          label: "⚡ Napięte",
          variant: "btn-danger",
          run: async (items) => bulkSentimentAction(items, "negative", false),
        },
        {
          key: "sent_reset",
          label: "↩️ Przywróć auto",
          variant: "btn-secondary",
          confirm: (items) => `Cofnąć ręczną korektę i przywrócić automatyczną ocenę dla ${items.length} pozycji?`,
          run: async (items) => bulkSentimentAction(items, "", true),
        },
      ],
    });

    async function bulkSentimentAction(items, label, reset) {
      const threads = items.filter((x) => x.target === "thread").map((x) => x.thread_key);
      const records = items.filter((x) => x.target === "record").map((x) => x.sentiment_id);
      let updated = 0;
      if (threads.length) {
        const r = await _apiJson("/api/sentiment/bulk-override", {
          method: "POST",
          body: JSON.stringify({ target: "thread", thread_keys: threads, label, reset }),
        });
        updated += Number(r.updated || 0);
      }
      if (records.length) {
        const r = await _apiJson("/api/sentiment/bulk-override", {
          method: "POST",
          body: JSON.stringify({ target: "record", sentiment_ids: records, label, reset }),
        });
        updated += Number(r.updated || 0);
      }
      _toast(
        reset
          ? `↩️ Przywrócono automatyczny sentyment dla ${updated} pozycji`
          : `✅ Zaktualizowano sentyment (${label}) dla ${updated} pozycji (+uczenie)`
      );
      if (B().triggerSentimentFilterUpdate) B().triggerSentimentFilterUpdate();
      if (W().loadSentimentLearning) W().loadSentimentLearning().catch(() => {});
    }

    // =========================================================================
    // B. TAB 3: PROAKTYWNOŚĆ & DZIEŃ
    // =========================================================================

    // 5. Upcoming events & reminders (#proactive-upcoming-tbody)
    enhanceList({
      id: "proactive-upcoming-tbody",
      showSearch: true,
      showDatePresets: true,
      futureDates: true,
      dateCol: 0,
      searchPlaceholder: "🔎 Filtruj spotkania i przypomnienia…",
      extractItem: (tr) => {
        const btn = tr.querySelector("[data-rem-id]");
        if (!btn) return null; // Calendar read-only rows aren't reminder-actionable
        const rid = Number(btn.getAttribute("data-rem-id") || 0);
        return rid ? { id: String(rid), reminder_id: rid } : null;
      },
      actions: [
        {
          key: "rem_done",
          label: "✓ Oznacz zrobione",
          variant: "btn-primary",
          run: async (items, ctx) => {
            const res = await ctx.runBatch(items, (it) =>
              _apiJson("/api/proactive/reminders/status", {
                method: "POST",
                body: JSON.stringify({ id: it.reminder_id, action: "done" }),
              }), { label: "Oznaczanie przypomnień" }
            );
            _toast(`✓ Oznaczono jako zrobione: ${res.ok}/${items.length}`);
            if (B().loadProactiveTab) await B().loadProactiveTab(false);
          },
        },
        {
          key: "rem_snooze",
          label: "💤 Przełóż +24h",
          variant: "btn-secondary",
          run: async (items, ctx) => {
            const res = await ctx.runBatch(items, (it) =>
              _apiJson("/api/proactive/reminders/status", {
                method: "POST",
                body: JSON.stringify({ id: it.reminder_id, action: "snooze" }),
              }), { label: "Przekładanie" }
            );
            _toast(`💤 Przełożono na jutro: ${res.ok}/${items.length}`);
            if (B().loadProactiveTab) await B().loadProactiveTab(false);
          },
        },
        {
          key: "rem_delete",
          label: "🗑️ Usuń zaznaczone",
          variant: "btn-danger",
          confirm: (items) => `Usunąć ${items.length} zaznaczonych przypomnień?`,
          run: async (items, ctx) => {
            const res = await ctx.runBatch(items, (it) =>
              _apiJson("/api/proactive/reminders/status", {
                method: "POST",
                body: JSON.stringify({ id: it.reminder_id, action: "delete" }),
              }), { label: "Usuwanie przypomnień" }
            );
            _toast(`🗑️ Usunięto przypomnień: ${res.ok}/${items.length}`);
            if (B().loadProactiveTab) await B().loadProactiveTab(false);
          },
        },
      ],
    });

    // 6. Active Chat Digests / Tasks (#proactive-digests-tbody)
    enhanceList({
      id: "proactive-digests-tbody",
      showSearch: true,
      showDatePresets: true,
      dateCol: 0,
      searchPlaceholder: "🔎 Filtruj sprawy z czatów…",
      extractItem: (tr) => {
        const btn = tr.querySelector("[data-digest-id]");
        const did = btn ? Number(btn.getAttribute("data-digest-id") || 0) : 0;
        return did ? { id: String(did), digest_id: did } : null;
      },
      actions: [
        {
          key: "dig_done",
          label: "✓ Zrobione",
          variant: "btn-primary",
          run: async (items, ctx) => {
            const res = await ctx.runBatch(items, (it) =>
              _apiJson("/api/proactive/digests/status", {
                method: "POST",
                body: JSON.stringify({ id: it.digest_id, action: "done" }),
              }), { label: "Zamykanie spraw" }
            );
            _toast(`✓ Oznaczono jako zrobione: ${res.ok}/${items.length}`);
            if (B().loadProactiveTab) await B().loadProactiveTab(false);
          },
        },
        {
          key: "dig_snooze",
          label: "💤 +24h",
          variant: "btn-secondary",
          run: async (items, ctx) => {
            const res = await ctx.runBatch(items, (it) =>
              _apiJson("/api/proactive/digests/status", {
                method: "POST",
                body: JSON.stringify({ id: it.digest_id, action: "snooze" }),
              }), { label: "Przekładanie spraw" }
            );
            _toast(`💤 Przełożono na jutro: ${res.ok}/${items.length}`);
            if (B().loadProactiveTab) await B().loadProactiveTab(false);
          },
        },
        {
          key: "dig_dismiss",
          label: "✖ Odrzuć",
          variant: "btn-danger",
          confirm: (items) => `Odrzucić ${items.length} zaznaczonych spraw z czatów?`,
          run: async (items, ctx) => {
            const res = await ctx.runBatch(items, (it) =>
              _apiJson("/api/proactive/digests/status", {
                method: "POST",
                body: JSON.stringify({ id: it.digest_id, action: "dismissed" }),
              }), { label: "Odrzucanie spraw" }
            );
            _toast(`✖ Odrzucono spraw: ${res.ok}/${items.length}`);
            if (B().loadProactiveTab) await B().loadProactiveTab(false);
          },
        },
      ],
    });

    // 7. Proactive Notification History (#proactive-log-tbody)
    enhanceList({
      id: "proactive-log-tbody",
      showSearch: true,
      showDatePresets: true,
      dateCol: 0,
      searchPlaceholder: "🔎 Filtruj historię powiadomień…",
    });

    // =========================================================================
    // C. TAB 4: PAMIĘĆ & GRAF WIEDZY
    // =========================================================================

    // 8. Inbox KG Duplicate Entities (#inbox-dups-list)
    enhanceList({
      id: "inbox-dups-list",
      itemSelector: ":scope > .inbox-item",
      showSearch: true,
      showDatePresets: false,
      searchPlaceholder: "🔎 Filtruj duplikaty encji…",
      extractItem: (card) => {
        const mrg = card.querySelector("[data-inbox-merge-src]");
        const ign = card.querySelector("[data-inbox-ignore-a]");
        if (!mrg && !ign) return null;
        const src = Number(mrg ? mrg.dataset.inboxMergeSrc : 0);
        const dst = Number(mrg ? mrg.dataset.inboxMergeDst : 0);
        const a = Number(ign ? ign.dataset.inboxIgnoreA : dst);
        const b = Number(ign ? ign.dataset.inboxIgnoreB : src);
        const reason = ign ? String(ign.dataset.inboxIgnoreReason || "") : "";
        return { id: `${a}:${b}`, src, dst, a, b, reason };
      },
      actions: [
        {
          key: "dup_merge",
          label: "🔀 Scal zaznaczone (B→A)",
          variant: "btn-primary",
          confirm: (items) => `Scalić ${items.length} zaznaczonych par duplikatów encji KG?`,
          run: async (items, ctx) => {
            const res = await ctx.runBatch(items, (it) =>
              _apiJson("/api/kg/entity/merge", {
                method: "POST",
                body: JSON.stringify({ source_entity_id: it.src, target_entity_id: it.dst }),
              }), { label: "Scalanie duplikatów KG", concurrency: 1 }
            );
            _toast(`🔀 Scalono par duplikatów: ${res.ok}/${items.length}`);
            if (E().loadKnowledgeInbox) await E().loadKnowledgeInbox();
          },
        },
        {
          key: "dup_ignore",
          label: "🙈 Ignoruj zaznaczone",
          variant: "btn-secondary",
          run: async (items, ctx) => {
            const res = await ctx.runBatch(items, (it) =>
              _apiJson("/api/kg/duplicates/ignore", {
                method: "POST",
                body: JSON.stringify({ entity_a_id: it.a, entity_b_id: it.b, reason: it.reason }),
              }), { label: "Ignorowanie par" }
            );
            _toast(`🙈 Zignorowano par duplikatów: ${res.ok}/${items.length}`);
            if (E().loadKnowledgeInbox) await E().loadKnowledgeInbox();
          },
        },
      ],
    });

    // 9. KG Entities (#kg-entities-tbody)
    enhanceList({
      id: "kg-entities-tbody",
      showSearch: true,
      showDatePresets: false,
      searchPlaceholder: "🔎 Filtruj encje (nazwa, typ, aliasy)…",
      extractItem: (tr) => {
        const delBtn = tr.querySelector("[data-kg-del-entity]");
        const eid = delBtn ? Number(delBtn.dataset.kgDelEntity || 0) : 0;
        const name = delBtn ? (delBtn.dataset.kgName || `#${eid}`) : "";
        return eid ? { id: String(eid), entity_id: eid, name } : null;
      },
      actions: [
        {
          key: "kg_ent_recl",
          label: "🏷️ Przekwalifikuj zakres",
          variant: "btn-primary",
          run: async (items) => {
            if (!B().openReclassifyModal) return;
            await B().openReclassifyModal({
              layer: "kg_entity",
              itemIds: items.map((x) => x.entity_id),
              label: `${items.length} zaznaczonych encji KG`,
              scope: "HOUSEHOLD",
            });
          },
        },
        {
          key: "kg_ent_merge",
          label: "🔀 Scal zaznaczone (2+ → w pierwszą)",
          variant: "btn-secondary",
          minItems: 2,
          confirm: (items) =>
            `Scalić ${items.length - 1} encji do docelowej „${items[0].name}”? Wszystkie ich relacje i aliasy zostaną przeniesione.`,
          run: async (items, ctx) => {
            const dst = items[0];
            const sources = items.slice(1);
            const res = await ctx.runBatch(sources, (src) =>
              _apiJson("/api/kg/entity/merge", {
                method: "POST",
                body: JSON.stringify({ source_entity_id: src.entity_id, target_entity_id: dst.entity_id }),
              }), { label: "Scalanie encji KG", concurrency: 1 }
            );
            _toast(`🔀 Scalono ${res.ok}/${sources.length} encji → „${dst.name}”`);
            if (B().loadKG) await B().loadKG();
          },
        },
        {
          key: "kg_ent_del_rels",
          label: "🗑️ Usuń (+relacje)",
          variant: "btn-danger",
          confirm: (items) => `Trwale usunąć ${items.length} zaznaczonych encji ORAZ wszystkie ich relacje?`,
          run: async (items, ctx) => {
            const res = await ctx.runBatch(items, (it) =>
              _apiJson("/api/kg/entity/delete", {
                method: "POST",
                body: JSON.stringify({ entity_id: it.entity_id, delete_relations: true }),
              }), { label: "Usuwanie encji" }
            );
            _toast(`🗑️ Usunięto encji (z relacjami): ${res.ok}/${items.length}`);
            if (B().loadKG) await B().loadKG();
          },
        },
        {
          key: "kg_ent_del_only",
          label: "🗑️ Usuń (same encje)",
          variant: "btn-secondary",
          confirm: (items) => `Usunąć ${items.length} zaznaczonych encji (pozostawiając relacje)?`,
          run: async (items, ctx) => {
            const res = await ctx.runBatch(items, (it) =>
              _apiJson("/api/kg/entity/delete", {
                method: "POST",
                body: JSON.stringify({ entity_id: it.entity_id, delete_relations: false }),
              }), { label: "Usuwanie encji" }
            );
            _toast(`🗑️ Usunięto encji: ${res.ok}/${items.length}`);
            if (B().loadKG) await B().loadKG();
          },
        },
      ],
    });

    // 10. KG Relations (#kg-relations-tbody)
    enhanceList({
      id: "kg-relations-tbody",
      showSearch: true,
      showDatePresets: true,
      dateCol: 0,
      searchPlaceholder: "🔎 Filtruj relacje (podmiot, predykat, obiekt)…",
      extractItem: (tr) => {
        const delBtn = tr.querySelector("[data-kg-del-rel]");
        const rid = delBtn ? Number(delBtn.dataset.kgDelRel || 0) : 0;
        return rid ? { id: String(rid), relation_id: rid } : null;
      },
      actions: [
        {
          key: "kg_rel_confirm",
          label: "✓ Zatwierdź",
          variant: "btn-primary",
          run: async (items, ctx) => bulkKgRelConfirm(items, true, ctx),
        },
        {
          key: "kg_rel_unconfirm",
          label: "○ Cofnij zatwierdzenie",
          variant: "btn-secondary",
          run: async (items, ctx) => bulkKgRelConfirm(items, false, ctx),
        },
        {
          key: "kg_rel_recl",
          label: "🏷️ Przekwalifikuj zakres",
          variant: "btn-secondary",
          run: async (items) => {
            if (!B().openReclassifyModal) return;
            await B().openReclassifyModal({
              layer: "kg_relation",
              itemIds: items.map((x) => x.relation_id),
              label: `${items.length} zaznaczonych relacji KG`,
              scope: "HOUSEHOLD",
            });
          },
        },
        {
          key: "kg_rel_del",
          label: "🗑️ Usuń zaznaczone",
          variant: "btn-danger",
          confirm: (items) => `Trwale usunąć ${items.length} zaznaczonych relacji z Grafu Wiedzy?`,
          run: async (items, ctx) => {
            const res = await ctx.runBatch(items, (it) =>
              _apiJson("/api/kg/relation/delete", {
                method: "POST",
                body: JSON.stringify({ relation_id: it.relation_id }),
              }), { label: "Usuwanie relacji" }
            );
            _toast(`🗑️ Usunięto relacji KG: ${res.ok}/${items.length}`);
            if (B().loadKG) await B().loadKG();
          },
        },
      ],
    });

    async function bulkKgRelConfirm(items, confirmed, ctx) {
      const rels = (B().getKgCache && B().getKgCache()?.relations) || [];
      const byId = new Map(rels.map((r) => [Number(r.relation_id), r]));
      const valid = items.map((it) => byId.get(it.relation_id)).filter(Boolean);
      const res = await ctx.runBatch(valid, (rel) =>
        _apiJson("/api/kg/relation/save", {
          method: "POST",
          body: JSON.stringify({
            relation_id: rel.relation_id,
            subject_name: rel.subject_name,
            predicate: rel.predicate,
            object_name: rel.object_name,
            confirmed: !!confirmed,
          }),
        }), { label: confirmed ? "Zatwierdzanie relacji" : "Cofanie zatwierdzenia" }
      );
      _toast(`${confirmed ? "✓ Zatwierdzono" : "○ Cofnięto zatwierdzenie"} relacji: ${res.ok}/${valid.length}`);
      if (B().loadKG) await B().loadKG();
    }

    // =========================================================================
    // D. TAB 5: OSOBY & BIOMETRIA GŁOSU
    // =========================================================================

    // 11. Persons Catalog (#persons-tbody)
    enhanceList({
      id: "persons-tbody",
      showSearch: false, // Already has #persons-search + #persons-relation-filter directly above
      showDatePresets: false,
      extractItem: (tr) => {
        const pid = tr.dataset.personRow || "";
        if (!pid) return null;
        const delBtn = tr.querySelector("[data-person-del]");
        const pname = (delBtn && delBtn.dataset.personName) || (tr.cells[0] ? tr.cells[0].textContent.trim().split("\n")[0] : pid);
        const isProtected = window.AlfredHousehold ? window.AlfredHousehold.isAdult(pid) : (pid === "przemek" || pid === "marta");
        const deletable = !!delBtn && !isProtected;
        return { id: pid, person_id: pid, display_name: pname, deletable, isProtected };
      },
      actions: [
        {
          key: "persons_merge",
          label: "🔀 Scal zaznaczone (2+ → w pierwszą)",
          variant: "btn-primary",
          minItems: 2,
          confirm: (items) => {
            const dst = items[0];
            const srcs = items.slice(1).filter((x) => !x.isProtected);
            if (!srcs.length) return "";
            return `Scalić ${srcs.length} osób (${srcs.map((s) => s.display_name).join(", ")}) do docelowej osoby „${dst.display_name}” (wraz z wiadomościami, L1/L3, sentymentem, KG i wzorcami głosu)?`;
          },
          run: async (items, ctx) => {
            const dst = items[0];
            const srcs = items.slice(1).filter((x) => !x.isProtected);
            if (!srcs.length) {
              _toast("Główni domownicy nie mogą być źródłem scalenia — zaznacz ich jako pierwszych (cel)", true);
              return;
            }
            const res = await ctx.runBatch(srcs, (src) =>
              _apiJson("/api/persons/merge", {
                method: "POST",
                body: JSON.stringify({
                  source_person_id: src.person_id,
                  target_person_id: dst.person_id,
                  dry_run: false,
                  merge_voiceprints: true,
                  merge_kg: true,
                  remap_messages: true,
                }),
              }), { label: "Scalanie kontaktów", concurrency: 1 }
            );
            _toast(`🔀 Scalono ${res.ok}/${srcs.length} osób → „${dst.display_name}”`);
            if (B().loadPersonsTab) await B().loadPersonsTab();
          },
        },
        {
          key: "persons_delete",
          label: "🗑️ Usuń zaznaczone",
          variant: "btn-danger",
          confirm: (items) => {
            const dels = items.filter((x) => x.deletable);
            if (!dels.length) return "";
            return `Usunąć ${dels.length} zaznaczonych osób z katalogu? (Dorośli domownicy są chronieni)`;
          },
          run: async (items, ctx) => {
            const dels = items.filter((x) => x.deletable);
            if (!dels.length) {
              _toast("Zaznaczone osoby to chronieni domownicy — brak pozycji do usunięcia", true);
              return;
            }
            const res = await ctx.runBatch(dels, (p) =>
              _apiJson("/api/persons/delete", {
                method: "POST",
                body: JSON.stringify({ person_id: p.person_id }),
              }), { label: "Usuwanie osób" }
            );
            _toast(`🗑️ Usunięto osób z katalogu: ${res.ok}/${dels.length}`);
            if (B().loadPersonsTab) await B().loadPersonsTab();
          },
        },
      ],
    });

    // 12. Smart Person Match Suggestions (#match-sug-list)
    enhanceList({
      id: "match-sug-list",
      itemSelector: ":scope > .inbox-item",
      showSearch: true,
      showDatePresets: false,
      searchPlaceholder: "🔎 Filtruj sugestie dopasowań…",
      extractItem: (card) => {
        const btn = card.querySelector("[data-accept-match-idx]");
        if (!btn) return null;
        const idx = Number(btn.dataset.acceptMatchIdx);
        const list = (E().getMatchSuggestionsCache && E().getMatchSuggestionsCache()) || [];
        const s = list[idx];
        if (!s) return null;
        return { id: `${s.platform}:${s.sender_id}:${s.suggested_person_id}`, suggestion: s };
      },
      actions: [
        {
          key: "match_accept_bulk",
          label: "🔗 Zatwierdź zaznaczone dopasowania",
          variant: "btn-primary",
          confirm: (items) => `Przypisać ${items.length} zaznaczonych kontaktów do zasugerowanych osób i przemapować wiadomości?`,
          run: async (items, ctx) => {
            const res = await ctx.runBatch(items, ({ suggestion: s }) =>
              _apiJson("/api/persons/link-contact", {
                method: "POST",
                body: JSON.stringify({
                  person_id: s.suggested_person_id,
                  platform: s.platform,
                  sender_id: s.sender_id,
                  display_name: s.contact_name,
                  phone: s.phone || "",
                  remap_messages: true,
                }),
              }), { label: "Przypisywanie sugestii", concurrency: 2 }
            );
            _toast(`🔗 Przypisano kontaktów: ${res.ok}/${items.length}`);
            if (B().loadPersonsTab) await B().loadPersonsTab();
            if (E().loadPersonMatchSuggestions) await E().loadPersonMatchSuggestions();
          },
        },
      ],
    });

    // 13. Contacts Discovery (#contacts-discovery-tbody)
    enhanceList({
      id: "contacts-discovery-tbody",
      showSearch: true,
      showDatePresets: false,
      searchPlaceholder: "🔎 Filtruj odkryte kontakty (nazwa, telefon, ID)…",
      targetPicker: "person",
      targetPickerPlaceholder: "Docelowa osoba…",
      extractItem: (tr) => {
        const btn = tr.querySelector("[data-link-contact-idx]");
        if (!btn) return null;
        const idx = Number(btn.dataset.linkContactIdx);
        const list = (B().getContactsCache && B().getContactsCache()) || [];
        const c = list[idx];
        if (!c) return null;
        return { id: `${c.platform}:${c.contact_id || c.phone || idx}`, contact: c };
      },
      actions: [
        {
          key: "contacts_link_bulk",
          label: "🔗 Przypisz zaznaczone do osoby",
          variant: "btn-primary",
          requireTarget: true,
          requireTargetMsg: "Wybierz docelową osobę z listy obok przycisku",
          run: async (items, ctx) => {
            const res = await ctx.runBatch(items, ({ contact: c }) =>
              _apiJson("/api/persons/link-contact", {
                method: "POST",
                body: JSON.stringify({
                  person_id: ctx.targetValue,
                  platform: c.platform,
                  contact_id: c.contact_id,
                  contact_name: c.display_name,
                  phone: c.phone,
                }),
              }), { label: "Mapowanie kontaktów", concurrency: 2 }
            );
            _toast(`🔗 Przypisano kontaktów: ${res.ok}/${items.length}`);
            if (B().loadPersonsTab) await B().loadPersonsTab();
          },
        },
        {
          key: "contacts_create_bulk",
          label: "➕ Utwórz nowe osoby (niezmapowane)",
          variant: "btn-secondary",
          confirm: (items) => {
            const unmapped = items.filter((x) => !x.contact.mapped_person_id);
            if (!unmapped.length) return "";
            return `Utworzyć ${unmapped.length} nowych wpisów w Katalogu osób na podstawie zaznaczonych niezmapowanych kontaktów?`;
          },
          run: async (items, ctx) => {
            const unmapped = items.filter((x) => !x.contact.mapped_person_id);
            if (!unmapped.length) {
              _toast("Wszystkie zaznaczone kontakty są już zmapowane do osób", true);
              return;
            }
            const res = await ctx.runBatch(unmapped, ({ contact: c }) =>
              _apiJson("/api/persons/save", {
                method: "POST",
                body: JSON.stringify({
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
                }),
              }), { label: "Tworzenie osób", concurrency: 1 }
            );
            _toast(`➕ Utworzono nowych osób: ${res.ok}/${unmapped.length}`);
            if (B().loadPersonsTab) await B().loadPersonsTab();
          },
        },
      ],
    });

    // 14. Biometrics WAV Samples (#bio-samples-tbody)
    enhanceList({
      id: "bio-samples-tbody",
      showSearch: true,
      showDatePresets: true,
      dateCol: 1,
      searchPlaceholder: "🔎 Filtruj próbki WAV (osoba, opis, źródło)…",
      targetPicker: "person",
      targetPickerPlaceholder: "Przenieś do osoby…",
      extractItem: (tr) => {
        const delBtn = tr.querySelector("[data-bio-del-sample-pid]");
        if (!delBtn) return null;
        const pid = delBtn.dataset.bioDelSamplePid;
        const sid = delBtn.dataset.bioDelSampleSid;
        return pid && sid ? { id: `${pid}:${sid}`, person_id: pid, sample_id: sid } : null;
      },
      actions: [
        {
          key: "bio_samples_move",
          label: "🔀 Przenieś zaznaczone",
          variant: "btn-primary",
          requireTarget: true,
          requireTargetMsg: "Wybierz docelową osobę z listy obok przycisku",
          confirm: (items, target) => `Przenieść ${items.length} zaznaczonych próbek WAV do „${target}” i przeliczyć wzorce?`,
          run: async (items, ctx) => {
            const movable = items.filter((it) => it.person_id !== ctx.targetValue);
            const res = await ctx.runBatch(movable, (it) =>
              _apiJson("/api/audio/biometrics/sample/reassign", {
                method: "POST",
                body: JSON.stringify({
                  from_person_id: it.person_id,
                  sample_id: it.sample_id,
                  to_person_id: ctx.targetValue,
                }),
              }), { label: "Przenoszenie próbek WAV", concurrency: 1 }
            );
            _toast(`🔀 Przeniesiono próbek WAV: ${res.ok}/${movable.length}`);
            if (B().loadBiometricsStatus) await B().loadBiometricsStatus();
          },
        },
        {
          key: "bio_samples_del",
          label: "🗑️ Usuń zaznaczone",
          variant: "btn-danger",
          confirm: (items) => `Usunąć ${items.length} zaznaczonych próbek WAV i przeliczyć wzorce głosu?`,
          run: async (items, ctx) => {
            const res = await ctx.runBatch(items, (it) =>
              _apiJson("/api/audio/biometrics/sample/delete", {
                method: "POST",
                body: JSON.stringify({ person_id: it.person_id, sample_id: it.sample_id }),
              }), { label: "Usuwanie próbek WAV", concurrency: 1 }
            );
            _toast(`🗑️ Usunięto próbek WAV: ${res.ok}/${items.length}`);
            if (B().loadBiometricsStatus) await B().loadBiometricsStatus();
          },
        },
      ],
    });

    // 15. Biometrics Post-Factum Clip Inbox (#bio-inbox-list)
    enhanceList({
      id: "bio-inbox-list",
      itemSelector: ":scope > .bio-inbox-item",
      showSearch: true,
      showDatePresets: true,
      searchPlaceholder: "🔎 Filtruj nagrania post factum (tekst, strefa, wykryty mówca)…",
      targetPicker: "person",
      targetPickerPlaceholder: "Przypisz klipy do…",
      extractItem: (card) => {
        const delBtn = card.querySelector("[data-bio-inbox-del]");
        const cid = delBtn ? delBtn.dataset.bioInboxDel : "";
        return cid ? { id: cid, clip_id: cid } : null;
      },
      actions: [
        {
          key: "bio_inbox_assign_bulk",
          label: "✅ Przypisz zaznaczone (+próbka +L1)",
          variant: "btn-primary",
          requireTarget: true,
          requireTargetMsg: "Wybierz docelową osobę z listy obok przycisku",
          run: async (items, ctx) => {
            const res = await ctx.runBatch(items, (it) =>
              _apiJson("/api/audio/biometrics/inbox/assign", {
                method: "POST",
                body: JSON.stringify({
                  clip_id: it.clip_id,
                  person_id: ctx.targetValue,
                  enroll_sample: true,
                  update_l1: true,
                }),
              }), { label: "Przypisywanie klipów", concurrency: 1 }
            );
            _toast(`✅ Przypisano klipów post factum: ${res.ok}/${items.length}`);
            if (B().loadBiometricsStatus) await B().loadBiometricsStatus({ silent: true });
            if (B().loadBiometricsInbox) await B().loadBiometricsInbox({ silent: true });
          },
        },
        {
          key: "bio_inbox_del_bulk",
          label: "🗑️ Usuń zaznaczone",
          variant: "btn-danger",
          confirm: (items) => `Usunąć ${items.length} zaznaczonych klipów z kolejki post factum?`,
          run: async (items, ctx) => {
            const res = await ctx.runBatch(items, (it) =>
              _apiJson("/api/audio/biometrics/inbox/delete", {
                method: "POST",
                body: JSON.stringify({ clip_id: it.clip_id }),
              }), { label: "Usuwanie klipów", concurrency: 2 }
            );
            _toast(`🗑️ Usunięto klipów z kolejki: ${res.ok}/${items.length}`);
            if (B().loadBiometricsInbox) await B().loadBiometricsInbox({ silent: true });
            if (B().loadBiometricsStatus) await B().loadBiometricsStatus({ silent: true });
          },
        },
      ],
    });

    // =========================================================================
    // E. TAB 6: SENTYMENT — PRZYKŁADY UCZĄCE
    // =========================================================================

    // 16. Sentiment Learning Examples (#sent-learn-tbody)
    enhanceList({
      id: "sent-learn-tbody",
      showSearch: false, // Already has #sent-learn-q + #sent-learn-filter-lbl
      showDatePresets: true,
      dateCol: 4,
      extractItem: (tr) => {
        const btn = tr.querySelector("[data-del-sent-learn]");
        const eid = btn ? Number(btn.dataset.delSentLearn || 0) : 0;
        return eid ? { id: String(eid), example_id: eid } : null;
      },
      actions: [
        {
          key: "sent_learn_del",
          label: "🗑️ Usuń zaznaczone przykłady",
          variant: "btn-danger",
          confirm: (items) => `Usunąć ${items.length} zaznaczonych przykładów uczących sentymentu?`,
          run: async (items, ctx) => {
            const res = await ctx.runBatch(items, (it) =>
              _apiJson("/api/sentiment/learning/delete", {
                method: "POST",
                body: JSON.stringify({ example_id: it.example_id }),
              }), { label: "Usuwanie przykładów" }
            );
            _toast(`🗑️ Usunięto przykładów uczących: ${res.ok}/${items.length}`);
            if (W().loadSentimentLearning) await W().loadSentimentLearning();
          },
        },
      ],
    });

    // =========================================================================
    // F. TAB 7: ŹRÓDŁA I INTEGRACJE (KOMUNIKATORY + KALENDARZE)
    // =========================================================================

    function buildChatBulkActions(refreshFn) {
      return [
        {
          key: "chats_scope_hh",
          label: "🏠 HOUSEHOLD",
          variant: "btn-primary",
          title: "Ustaw zakres HOUSEHOLD (wspólne domowe) dla wszystkich zaznaczonych czatów",
          run: async (items) => {
            const r = await _apiJson("/api/bridges/chats/bulk-action", {
              method: "POST",
              body: JSON.stringify({ action: "set_scope", scope: "HOUSEHOLD", chats: items }),
            });
            _toast(`🏠 Zmieniono zakres na HOUSEHOLD dla ${r.affected ?? items.length} czatów`);
            await refreshFn();
          },
        },
        ...((window.AlfredHousehold?.adults?.() || [{ id: "przemek", display_name: "Przemek" }, { id: "marta", display_name: "Marta" }]).map((m) => ({
          key: `chats_scope_${m.id}`,
          label: `🔐 PRIVATE:${m.id}`,
          variant: "btn-secondary",
          run: async (items) => {
            const r = await _apiJson("/api/bridges/chats/bulk-action", {
              method: "POST",
              body: JSON.stringify({ action: "set_scope", scope: `PRIVATE:${m.id}`, chats: items }),
            });
            _toast(`🔐 Przeniesiono do sejfu ${m.display_name}: ${r.affected ?? items.length} czatów`);
            await refreshFn();
          },
        }))),
        {
          key: "chats_ignore_keep",
          label: "🚫 Ignoruj (zachowaj bazę)",
          variant: "btn-secondary",
          confirm: (items) => `Dodać ${items.length} zaznaczonych czatów do listy ignorowanych (zachowując dotychczasowe dane w bazie)?`,
          run: async (items) => {
            const r = await _apiJson("/api/bridges/chats/bulk-action", {
              method: "POST",
              body: JSON.stringify({
                action: "ignore",
                delete_db: false,
                delete_memory: false,
                reason: "Masowe ignorowanie w panelu admina",
                chats: items,
              }),
            });
            _toast(`🚫 Zignorowano czatów: ${r.affected ?? items.length}`);
            await refreshFn();
          },
        },
        {
          key: "chats_ignore_purge",
          label: "🚫🗑️ Ignoruj + usuń z bazy i pamięci",
          variant: "btn-danger",
          confirm: (items) =>
            `Zignorować ${items.length} zaznaczonych czatów ORAZ usunąć ich wiadomości z bazy i pochodną pamięć L2/L3/sentyment? (Utworzony zostanie snapshot Undo)`,
          run: async (items) => {
            const r = await _apiJson("/api/bridges/chats/bulk-action", {
              method: "POST",
              body: JSON.stringify({
                action: "ignore",
                delete_db: true,
                delete_memory: true,
                reason: "Masowe ignorowanie + czyszczenie w panelu admina",
                chats: items,
              }),
            });
            const p = r.purged || {};
            _toast(`🚫🗑️ Zignorowano ${r.affected ?? items.length} czatów (usunięto wiad.: ${p.messages_deleted ?? 0}, L2: ${p.l2_deleted ?? 0}, L3: ${p.l3_deleted ?? 0})`);
            await refreshFn();
          },
        },
        {
          key: "chats_unignore",
          label: "✅ Przywróć",
          variant: "btn-secondary",
          run: async (items) => {
            const r = await _apiJson("/api/bridges/chats/bulk-action", {
              method: "POST",
              body: JSON.stringify({ action: "unignore", chats: items }),
            });
            _toast(`✅ Przywrócono z ignorowanych: ${r.affected ?? items.length} czatów`);
            await refreshFn();
          },
        },
      ];
    }

    async function refreshBridgesAndBackfill() {
      if (B().loadBridgesTab) await B().loadBridgesTab();
      if (B().loadBackfillChatsCatalog) await B().loadBackfillChatsCatalog(false);
    }

    // 17. Chat Scopes (#chat-scopes-tbody)
    enhanceList({
      id: "chat-scopes-tbody",
      showSearch: false, // Already has dedicated filter-bar above (#chat-scopes-filter etc.)
      showDatePresets: true,
      dateCol: 3,
      extractItem: (tr) => {
        const sel = tr.querySelector("[data-chat-scope-plat]");
        if (!sel) return null;
        const platform = sel.dataset.chatScopePlat;
        const chat_id = sel.dataset.chatScopeId;
        const cache = (B().getBridgeChatsCache && B().getBridgeChatsCache()) || [];
        const obj = cache.find((c) => c.platform === platform && c.chat_id === chat_id);
        return {
          id: `${platform}:${chat_id}`,
          platform,
          chat_id,
          chat_name: (obj && obj.chat_name) || chat_id,
          is_group: !!(obj && obj.is_group),
          owner: (obj && obj.owner_user_id) || "",
        };
      },
      actions: buildChatBulkActions(refreshBridgesAndBackfill),
    });

    // 18. Ignored Chats (#ignored-chats-tbody)
    enhanceList({
      id: "ignored-chats-tbody",
      showSearch: false, // Has #ignored-plat-filter, #ignored-type-filter, #ignored-q-filter
      showDatePresets: true,
      dateCol: 2,
      extractItem: (tr) => {
        const btn = tr.querySelector("[data-unignore-plat]");
        if (!btn) return null;
        const platform = btn.dataset.unignorePlat;
        const chat_id = btn.dataset.unignoreId;
        const chat_name = btn.dataset.unignoreName || chat_id;
        return { id: `${platform}:${chat_id}`, platform, chat_id, chat_name };
      },
      actions: [
        {
          key: "ign_purge_bulk",
          label: "🧹 Wyczyść dane zaznaczonych",
          variant: "btn-danger",
          confirm: (items) => `Usunąć pozostałe wiadomości oraz pamięć L2/L3/sentyment dla ${items.length} ignorowanych czatów?`,
          run: async (items) => {
            const r = await _apiJson("/api/bridges/chats/bulk-action", {
              method: "POST",
              body: JSON.stringify({
                action: "purge_ignored",
                delete_db: true,
                delete_memory: true,
                chats: items,
              }),
            });
            const p = r.purged || {};
            _toast(`🧹 Wyczyszczono ${r.affected ?? items.length} czatów (wiad.: ${p.messages_deleted ?? 0}, L2: ${p.l2_deleted ?? 0}, L3: ${p.l3_deleted ?? 0})`);
            await refreshBridgesAndBackfill();
          },
        },
        {
          key: "ign_unignore_bulk",
          label: "✅ Przywróć zaznaczone",
          variant: "btn-primary",
          run: async (items) => {
            const r = await _apiJson("/api/bridges/chats/bulk-action", {
              method: "POST",
              body: JSON.stringify({ action: "unignore", chats: items }),
            });
            _toast(`✅ Przywrócono ${r.affected ?? items.length} czatów z listy ignorowanych`);
            await refreshBridgesAndBackfill();
          },
        },
      ],
    });

    // 19. Selective Backfill Chats (#bf-sel-tbody) — uses native .bf-sel-chk + unified date presets + bulk scope/ignore/unignore!
    enhanceList({
      id: "bf-sel-tbody",
      nativeCheckboxSelector: ".bf-sel-chk",
      showSearch: false, // Already has rich platform/type/owner/group/person/q filter-bar
      showDatePresets: true,
      dateCol: 3, // History range column (shows oldest → newest date)
      extractItem: (tr) => {
        const cb = tr.querySelector(".bf-sel-chk");
        if (!cb) return null;
        const key = cb.value;
        const all = (B().getBackfillCatalogAll && B().getBackfillCatalogAll()) || [];
        const obj = all.find((c) => `${c.platform}|${c.owner}|${c.chat_id}` === key);
        if (!obj) return { id: key };
        return {
          id: key,
          platform: obj.platform,
          chat_id: obj.chat_id,
          canonical_chat_id: obj.canonical_chat_id || obj.chat_id,
          chat_name: obj.chat_name || obj.chat_id,
          is_group: !!obj.is_group,
          owner: obj.owner || "",
          ignored: !!obj.ignored,
        };
      },
      actions: buildChatBulkActions(refreshBridgesAndBackfill),
    });

    // 20. Calendar Sources (#cal-sources-tbody)
    enhanceList({
      id: "cal-sources-tbody",
      showSearch: true,
      showDatePresets: false,
      searchPlaceholder: "🔎 Filtruj kalendarze (nazwa, zakres, tryb)…",
      extractItem: (tr) => {
        const btn = tr.querySelector("[data-cal-del]");
        const cid = btn ? Number(btn.dataset.calDel || 0) : 0;
        return cid ? { id: String(cid), calendar_id: cid } : null;
      },
      actions: [
        {
          key: "cal_test_bulk",
          label: "🔄 Testuj / Synchronizuj",
          variant: "btn-primary",
          run: async (items, ctx) => {
            const res = await ctx.runBatch(items, (it) =>
              _apiJson("/api/calendars/source/test", {
                method: "POST",
                body: JSON.stringify({ calendar_id: it.calendar_id }),
              }), { label: "Synchronizacja kalendarzy", concurrency: 2 }
            );
            _toast(`🔄 Zsynchronizowano kalendarzy: ${res.ok}/${items.length}`);
            if (W().loadCalendarsOverview) await W().loadCalendarsOverview();
          },
        },
        {
          key: "cal_enable_bulk",
          label: "✅ Włącz",
          variant: "btn-secondary",
          run: async (items, ctx) => bulkCalendarEnabled(items, true, ctx),
        },
        {
          key: "cal_disable_bulk",
          label: "⏸️ Wyłącz",
          variant: "btn-secondary",
          run: async (items, ctx) => bulkCalendarEnabled(items, false, ctx),
        },
        {
          key: "cal_del_bulk",
          label: "🗑️ Usuń zaznaczone",
          variant: "btn-danger",
          confirm: (items) => `Usunąć ${items.length} zaznaczonych kalendarzy z Alfreda? (Wydarzenia w Google Calendar pozostają nietknięte)`,
          run: async (items, ctx) => {
            const res = await ctx.runBatch(items, (it) =>
              _apiJson("/api/calendars/source/delete", {
                method: "POST",
                body: JSON.stringify({ calendar_id: it.calendar_id }),
              }), { label: "Usuwanie kalendarzy" }
            );
            _toast(`🗑️ Usunięto kalendarzy: ${res.ok}/${items.length}`);
            if (W().loadCalendarsOverview) await W().loadCalendarsOverview();
          },
        },
      ],
    });

    async function bulkCalendarEnabled(items, enabled, ctx) {
      const ov = (W().getCalendarOverview && W().getCalendarOverview()) || {};
      const byId = new Map((ov.calendars || []).map((c) => [Number(c.calendar_id), c]));
      const valid = items.map((it) => byId.get(it.calendar_id)).filter(Boolean);
      const res = await ctx.runBatch(valid, (cal) =>
        _apiJson("/api/calendars/source/save", {
          method: "POST",
          body: JSON.stringify({ ...cal, enabled: !!enabled }),
        }), { label: enabled ? "Włączanie kalendarzy" : "Wyłączanie kalendarzy" }
      );
      _toast(`${enabled ? "✅ Włączono" : "⏸️ Wyłączono"} kalendarzy: ${res.ok}/${valid.length}`);
      if (W().loadCalendarsOverview) await W().loadCalendarsOverview();
    }

    // 21. Calendar Events (#cal-events-tbody)
    enhanceList({
      id: "cal-events-tbody",
      showSearch: true,
      showDatePresets: true,
      futureDates: true,
      dateCol: 0,
      searchPlaceholder: "🔎 Filtruj wydarzenia (tytuł, kalendarz, miejsce)…",
      extractItem: (tr) => {
        const btn = tr.querySelector("[data-cal-del-ev]");
        if (!btn) return null; // Read-only ICS events cannot be deleted from Google Calendar
        const gevId = btn.dataset.calDelEv;
        const cid = Number(btn.dataset.calDelEvCid || 0);
        return gevId && cid ? { id: `${cid}:${gevId}`, calendar_id: cid, google_event_id: gevId } : null;
      },
      actions: [
        {
          key: "cal_ev_del_bulk",
          label: "🗑️ Usuń zaznaczone z Google Calendar",
          variant: "btn-danger",
          confirm: (items) => `Trwale usunąć ${items.length} zaznaczonych wydarzeń z Google Calendar?`,
          run: async (items, ctx) => {
            const res = await ctx.runBatch(items, (it) =>
              _apiJson("/api/calendars/events/delete", {
                method: "POST",
                body: JSON.stringify({ calendar_id: it.calendar_id, google_event_id: it.google_event_id }),
              }), { label: "Usuwanie wydarzeń", concurrency: 2 }
            );
            _toast(`🗑️ Usunięto wydarzeń z Google Calendar: ${res.ok}/${items.length}`);
            if (W().loadCalendarEvents) await W().loadCalendarEvents();
          },
        },
      ],
    });

    // =========================================================================
    // G. TAB 8 & 9: SYSTEM, KONFIGURACJA & AUDYT
    // =========================================================================

    // 22. Docker Containers (#containers-tbody)
    enhanceList({
      id: "containers-tbody",
      showSearch: true,
      showDatePresets: false,
      searchPlaceholder: "🔎 Filtruj kontenery (usługa, obraz, stan)…",
      extractItem: (tr) => {
        const btn = tr.querySelector("[data-restart-svc]");
        const svc = btn ? btn.dataset.restartSvc : "";
        return svc ? { id: svc, service: svc } : null;
      },
      actions: [
        {
          key: "docker_restart_bulk",
          label: "🔄 Zrestartuj zaznaczone",
          variant: "btn-primary",
          confirm: (items) => `Zrestartować ${items.length} zaznaczonych kontenerów (${items.map((x) => x.service).join(", ")})?`,
          run: async (items, ctx) => {
            const res = await ctx.runBatch(items, (it) =>
              _apiJson("/api/docker/restart", {
                method: "POST",
                body: JSON.stringify({ service: it.service }),
              }), { label: "Restart kontenerów", concurrency: 1 }
            );
            _toast(`🔄 Zrestartowano kontenerów: ${res.ok}/${items.length}`);
            if (B().loadOverview) await B().loadOverview();
          },
        },
      ],
    });

    // 23. Router Learning Examples (#router-ex-tbody)
    enhanceList({
      id: "router-ex-tbody",
      showSearch: false, // Already has #router-ex-q + #router-ex-label
      showDatePresets: true,
      dateCol: 4,
      extractItem: (tr) => {
        const btn = tr.querySelector("[data-del-router-ex]");
        const id = btn ? Number(btn.dataset.delRouterEx || 0) : 0;
        return id ? { id: String(id), example_id: id } : null;
      },
      actions: [
        {
          key: "router_ex_del_bulk",
          label: "🗑️ Usuń zaznaczone",
          variant: "btn-danger",
          confirm: (items) => `Usunąć ${items.length} zaznaczonych przykładów douczania routera?`,
          run: async (items, ctx) => {
            const res = await ctx.runBatch(items, (it) =>
              _apiJson("/api/router/examples/delete", {
                method: "POST",
                body: JSON.stringify({ id: it.example_id }),
              }), { label: "Usuwanie przykładów routera" }
            );
            _toast(`🗑️ Usunięto przykładów routera: ${res.ok}/${items.length}`);
            if (W().loadRouterExamples) await W().loadRouterExamples();
          },
        },
      ],
    });

    // 28. Host Backup Archives (#backup-archives-tbody)
    enhanceList({
      id: "backup-archives-tbody",
      showSearch: true,
      showDatePresets: true,
      dateCol: 0,
      searchPlaceholder: "🔎 Filtruj archiwa (nazwa, tag, komponent)…",
      extractItem: (tr) => {
        const fn = tr.dataset.bkFile || tr.querySelector("[data-bk-delete]")?.dataset?.bkDelete || "";
        return fn ? { id: fn, filename: fn } : null;
      },
      actions: [
        {
          key: "backup_archive_del_bulk",
          label: "🗑️ Usuń zaznaczone archiwa",
          variant: "btn-danger",
          confirm: (items) => `Trwale usunąć ${items.length} zaznaczonych archiwów backupu z hosta?`,
          run: async (items) => {
            await _apiJson("/api/backup/archive/delete", {
              method: "POST",
              body: JSON.stringify({ filenames: items.map((x) => x.filename) }),
            });
            _toast(`🗑️ Usunięto archiwów backupu: ${items.length}`);
            if (window.AlfredExt?.loadBackupStatus) await window.AlfredExt.loadBackupStatus();
          },
        },
      ],
    });

    // 29. Shopping List (#shopping-items-tbody)
    enhanceList({
      id: "shopping-items-tbody",
      showSearch: true,
      showDatePresets: true,
      dateCol: 0,
      searchPlaceholder: "🔎 Filtruj produkty (nazwa, sklep, kategoria, notatka)…",
      extractItem: (tr) => {
        const id = Number(tr.dataset.shopId || 0);
        return id ? { id: String(id), item_id: id } : null;
      },
      actions: [
        {
          key: "shop_bought_bulk",
          label: "✅ Oznacz jako kupione",
          variant: "btn-primary",
          run: async (items) => {
            await _apiJson("/api/shopping/bulk", {
              method: "POST",
              body: JSON.stringify({ item_ids: items.map((x) => x.item_id), action: "mark_bought" }),
            });
            _toast(`✅ Oznaczono jako kupione: ${items.length}`);
            if (window.AlfredLedger?.loadShoppingTab) await window.AlfredLedger.loadShoppingTab();
          },
        },
        {
          key: "shop_open_bulk",
          label: "↩️ Do kupienia",
          variant: "btn-secondary",
          run: async (items) => {
            await _apiJson("/api/shopping/bulk", {
              method: "POST",
              body: JSON.stringify({ item_ids: items.map((x) => x.item_id), action: "mark_open" }),
            });
            _toast(`↩️ Przywrócono do kupienia: ${items.length}`);
            if (window.AlfredLedger?.loadShoppingTab) await window.AlfredLedger.loadShoppingTab();
          },
        },
        {
          key: "shop_to_exp_bulk",
          label: "💸 Kupione → Wydatek",
          variant: "btn-secondary",
          run: async (items) => {
            const amt = window.prompt(`Łączna kwota (PLN) za ${items.length} zaznaczonych pozycji:`, "");
            if (!amt) return;
            await _apiJson("/api/shopping/to-expense", {
              method: "POST",
              body: JSON.stringify({ item_ids: items.map((x) => x.item_id), amount: amt }),
            });
            _toast(`💸 Zapisano wydatek i odhaczono ${items.length} poz.`);
            if (window.AlfredLedger?.loadShoppingTab) await window.AlfredLedger.loadShoppingTab();
          },
        },
        {
          key: "shop_del_bulk",
          label: "🗑️ Usuń zaznaczone",
          variant: "btn-danger",
          confirm: (items) => `Usunąć ${items.length} zaznaczonych pozycji z listy zakupów?`,
          run: async (items) => {
            await _apiJson("/api/shopping/bulk", {
              method: "POST",
              body: JSON.stringify({ item_ids: items.map((x) => x.item_id), action: "delete" }),
            });
            _toast(`🗑️ Usunięto z listy zakupów: ${items.length}`);
            if (window.AlfredLedger?.loadShoppingTab) await window.AlfredLedger.loadShoppingTab();
          },
        },
      ],
    });

    // 30. Single Expenses (#expenses-single-tbody)
    enhanceList({
      id: "expenses-single-tbody",
      showSearch: true,
      showDatePresets: true,
      externalFilter: true,
      externalSort: true,
      lazyPageSize: 0,
      dateCol: 0,
      searchPlaceholder: "🔎 Filtruj wydatki (opis, sklep, kategoria, płatnik, dotyczy)…",
      extractItem: (tr) => {
        const id = Number(tr.dataset.expId || 0);
        return id ? { id: String(id), expense_id: id } : null;
      },
      actions: [
        {
          key: "exp_cat_bulk",
          label: "🏷️ Kategoria",
          variant: "btn-secondary",
          run: async (items) => {
            const cat = window.prompt("Nowa kategoria (spożywcze / dom i rachunki / przedszkole i dziecko / zdrowie / transport i auto / rozrywka i wyjścia / ubrania / subskrypcje / inne):", "spożywcze");
            if (!cat) return;
            await _apiJson("/api/expenses/bulk", {
              method: "POST",
              body: JSON.stringify({ expense_ids: items.map((x) => x.expense_id), action: "set_category", category: cat }),
            });
            _toast(`🏷️ Zmieniono kategorię dla ${items.length} wydatków`);
            if (window.AlfredLedger?.loadExpensesTab) await window.AlfredLedger.loadExpensesTab();
          },
        },
        {
          key: "exp_payer_bulk",
          label: "👤 Płatnik",
          variant: "btn-secondary",
          run: async (items) => {
            const adults = window.AlfredHousehold?.adultIds?.() || ["przemek", "marta"];
            const defPayer = window.AlfredAuth?.getCurrentUserId?.() || adults[0] || "przemek";
            const payer = window.prompt(`Nowy płatnik (${adults.join(" / ")}):`, defPayer);
            if (!payer) return;
            await _apiJson("/api/expenses/bulk", {
              method: "POST",
              body: JSON.stringify({ expense_ids: items.map((x) => x.expense_id), action: "set_payer", paid_by: payer }),
            });
            _toast(`👤 Zmieniono płatnika dla ${items.length} wydatków`);
            if (window.AlfredLedger?.loadExpensesTab) await window.AlfredLedger.loadExpensesTab();
          },
        },
        {
          key: "exp_ben_bulk",
          label: "🎯 Dotyczy",
          variant: "btn-secondary",
          run: async (items) => {
            const bens = ["wspolne", "dom", ...(window.AlfredHousehold?.allIds?.() || ["przemek", "marta", "romek"])];
            const ben = window.prompt(`Kogo/czego dotyczy (${bens.join(" / ")}):`, "wspolne");
            if (!ben) return;
            await _apiJson("/api/expenses/bulk", {
              method: "POST",
              body: JSON.stringify({ expense_ids: items.map((x) => x.expense_id), action: "set_beneficiary", beneficiary: ben }),
            });
            _toast(`🎯 Zmieniono „Dotyczy” dla ${items.length} wydatków`);
            if (window.AlfredLedger?.loadExpensesTab) await window.AlfredLedger.loadExpensesTab();
          },
        },
        {
          key: "exp_sec_bulk",
          label: "📂 Przenieś sekcję",
          variant: "btn-secondary",
          run: async (items) => {
            const sec = window.prompt("Docelowa sekcja (purchases = Zakupy / bills = Opłaty / vehicles = Pojazdy):", "purchases");
            if (!sec) return;
            await _apiJson("/api/expenses/bulk", {
              method: "POST",
              body: JSON.stringify({ expense_ids: items.map((x) => x.expense_id), action: "set_section", expense_section: sec }),
            });
            _toast(`📂 Przeniesiono ${items.length} wydatków do sekcji: ${sec}`);
            if (window.AlfredLedger?.loadExpensesTab) await window.AlfredLedger.loadExpensesTab();
          },
        },
        {
          key: "exp_del_bulk",
          label: "🗑️ Usuń zaznaczone",
          variant: "btn-danger",
          confirm: (items) => `Trwale usunąć ${items.length} zaznaczonych wydatków?`,
          run: async (items) => {
            await _apiJson("/api/expenses/bulk", {
              method: "POST",
              body: JSON.stringify({ expense_ids: items.map((x) => x.expense_id), action: "delete" }),
            });
            _toast(`🗑️ Usunięto wydatków: ${items.length}`);
            if (window.AlfredLedger?.loadExpensesTab) await window.AlfredLedger.loadExpensesTab();
          },
        },
      ],
    });

    // 31. Recurring Expenses (#expenses-recurring-tbody)
    enhanceList({
      id: "expenses-recurring-tbody",
      showSearch: true,
      showDatePresets: false,
      searchPlaceholder: "🔎 Filtruj wydatki powtarzalne (nazwa, odbiorca, kategoria, płatnik, dotyczy)…",
      extractItem: (tr) => {
        const id = Number(tr.dataset.recId || 0);
        return id ? { id: String(id), recurring_id: id } : null;
      },
      actions: [
        {
          key: "rec_log_bulk",
          label: "💸 Zaksięguj stałe teraz",
          variant: "btn-primary",
          run: async (items) => {
            const r = await _apiJson("/api/expenses/recurring/bulk", {
              method: "POST",
              body: JSON.stringify({ recurring_ids: items.map((x) => x.recurring_id), action: "log_now" }),
            });
            const skipMsg = r.skipped_variable ? ` (pominięto ${r.skipped_variable} ze zmienną kwotą — zaksięguj je przyciskiem 💸 w wierszu)` : "";
            _toast(`💸 Zaksięgowano: ${r.changed ?? 0}${skipMsg}`);
            if (window.AlfredLedger?.loadExpensesTab) await window.AlfredLedger.loadExpensesTab();
          },
        },
        {
          key: "rec_payer_bulk",
          label: "👤 Płatnik",
          variant: "btn-secondary",
          run: async (items) => {
            const payer = window.prompt("Nowy płatnik (przemek / marta):", "przemek");
            if (!payer) return;
            await _apiJson("/api/expenses/recurring/bulk", {
              method: "POST",
              body: JSON.stringify({ recurring_ids: items.map((x) => x.recurring_id), action: "set_payer", paid_by: payer }),
            });
            _toast(`👤 Zmieniono płatnika dla ${items.length} reguł`);
            if (window.AlfredLedger?.loadExpensesTab) await window.AlfredLedger.loadExpensesTab();
          },
        },
        {
          key: "rec_ben_bulk",
          label: "🎯 Dotyczy",
          variant: "btn-secondary",
          run: async (items) => {
            const ben = window.prompt("Kogo/czego dotyczy (dom / wspolne / romek / przemek / marta):", "dom");
            if (!ben) return;
            await _apiJson("/api/expenses/recurring/bulk", {
              method: "POST",
              body: JSON.stringify({ recurring_ids: items.map((x) => x.recurring_id), action: "set_beneficiary", beneficiary: ben }),
            });
            _toast(`🎯 Zmieniono „Dotyczy” dla ${items.length} reguł`);
            if (window.AlfredLedger?.loadExpensesTab) await window.AlfredLedger.loadExpensesTab();
          },
        },
        {
          key: "rec_pause_bulk",
          label: "⏸️ Wstrzymaj",
          variant: "btn-secondary",
          run: async (items) => {
            await _apiJson("/api/expenses/recurring/bulk", {
              method: "POST",
              body: JSON.stringify({ recurring_ids: items.map((x) => x.recurring_id), action: "pause" }),
            });
            _toast(`⏸️ Wstrzymano: ${items.length}`);
            if (window.AlfredLedger?.loadExpensesTab) await window.AlfredLedger.loadExpensesTab();
          },
        },
        {
          key: "rec_act_bulk",
          label: "▶️ Aktywuj",
          variant: "btn-secondary",
          run: async (items) => {
            await _apiJson("/api/expenses/recurring/bulk", {
              method: "POST",
              body: JSON.stringify({ recurring_ids: items.map((x) => x.recurring_id), action: "activate" }),
            });
            _toast(`▶️ Aktywowano: ${items.length}`);
            if (window.AlfredLedger?.loadExpensesTab) await window.AlfredLedger.loadExpensesTab();
          },
        },
        {
          key: "rec_del_bulk",
          label: "🗑️ Usuń zaznaczone",
          variant: "btn-danger",
          confirm: (items) => `Usunąć ${items.length} zaznaczonych opłat?`,
          run: async (items) => {
            await _apiJson("/api/expenses/recurring/bulk", {
              method: "POST",
              body: JSON.stringify({ recurring_ids: items.map((x) => x.recurring_id), action: "delete" }),
            });
            _toast(`🗑️ Usunięto opłat: ${items.length}`);
            if (window.AlfredLedger?.loadExpensesTab) await window.AlfredLedger.loadExpensesTab();
          },
        },
      ],
    });

    // 31b. Paid Bills History (#expenses-bills-history-tbody)
    enhanceList({
      id: "expenses-bills-history-tbody",
      showSearch: true,
      showDatePresets: true,
      dateCol: 0,
      searchPlaceholder: "🔎 Filtruj zaksięgowane opłaty (opis, dostawca, nr faktury, płatnik)…",
      extractItem: (tr) => {
        const id = Number(tr.dataset.expId || 0);
        return id ? { id: String(id), expense_id: id } : null;
      },
      actions: [
        {
          key: "bills_sec_bulk",
          label: "📂 Przenieś sekcję",
          variant: "btn-secondary",
          run: async (items) => {
            const sec = window.prompt("Docelowa sekcja (purchases = Zakupy / bills = Opłaty / vehicles = Pojazdy):", "purchases");
            if (!sec) return;
            await _apiJson("/api/expenses/bulk", {
              method: "POST",
              body: JSON.stringify({ expense_ids: items.map((x) => x.expense_id), action: "set_section", expense_section: sec }),
            });
            _toast(`📂 Przeniesiono ${items.length} opłat`);
            if (window.AlfredLedger?.loadExpensesTab) await window.AlfredLedger.loadExpensesTab();
          },
        },
        {
          key: "bills_payer_bulk",
          label: "👤 Płatnik",
          variant: "btn-secondary",
          run: async (items) => {
            const adults = window.AlfredHousehold?.adultIds?.() || ["przemek", "marta"];
            const payer = window.prompt(`Nowy płatnik (${adults.join(" / ")}):`, window.AlfredAuth?.getCurrentUserId?.() || adults[0] || "przemek");
            if (!payer) return;
            await _apiJson("/api/expenses/bulk", {
              method: "POST",
              body: JSON.stringify({ expense_ids: items.map((x) => x.expense_id), action: "set_payer", paid_by: payer }),
            });
            _toast(`👤 Zmieniono płatnika dla ${items.length} opłat`);
            if (window.AlfredLedger?.loadExpensesTab) await window.AlfredLedger.loadExpensesTab();
          },
        },
        {
          key: "bills_del_bulk",
          label: "🗑️ Usuń zaznaczone",
          variant: "btn-danger",
          confirm: (items) => `Trwale usunąć ${items.length} zaksięgowanych opłat?`,
          run: async (items) => {
            await _apiJson("/api/expenses/bulk", {
              method: "POST",
              body: JSON.stringify({ expense_ids: items.map((x) => x.expense_id), action: "delete" }),
            });
            _toast(`🗑️ Usunięto: ${items.length}`);
            if (window.AlfredLedger?.loadExpensesTab) await window.AlfredLedger.loadExpensesTab();
          },
        },
      ],
    });

    // 31c. Vehicle Expenses (#expenses-vehicles-tbody)
    enhanceList({
      id: "expenses-vehicles-tbody",
      showSearch: true,
      showDatePresets: true,
      externalFilter: true,
      externalSort: true,
      lazyPageSize: 0,
      dateCol: 0,
      searchPlaceholder: "🔎 Filtruj wydatki pojazdów (pojazd, paliwo, warsztat, OC/AC, nr faktury)…",
      extractItem: (tr) => {
        const id = Number(tr.dataset.expId || 0);
        return id ? { id: String(id), expense_id: id } : null;
      },
      actions: [
        {
          key: "veh_type_bulk",
          label: "🔧 Typ kosztu",
          variant: "btn-secondary",
          run: async (items) => {
            const vt = window.prompt("Typ kosztu pojazdu (fuel / service / insurance / inspection / tires / parts / wash / tolls / tax_fees / other):", "service");
            if (!vt) return;
            await _apiJson("/api/expenses/bulk", {
              method: "POST",
              body: JSON.stringify({ expense_ids: items.map((x) => x.expense_id), action: "set_vehicle_expense_type", vehicle_expense_type: vt }),
            });
            _toast(`🔧 Zmieniono typ kosztu dla ${items.length} pozycji`);
            if (window.AlfredLedger?.loadVehiclesPanel) await window.AlfredLedger.loadVehiclesPanel();
          },
        },
        {
          key: "veh_payer_bulk",
          label: "👤 Płatnik",
          variant: "btn-secondary",
          run: async (items) => {
            const adults = window.AlfredHousehold?.adultIds?.() || ["przemek", "marta"];
            const payer = window.prompt(`Nowy płatnik (${adults.join(" / ")}):`, window.AlfredAuth?.getCurrentUserId?.() || adults[0] || "przemek");
            if (!payer) return;
            await _apiJson("/api/expenses/bulk", {
              method: "POST",
              body: JSON.stringify({ expense_ids: items.map((x) => x.expense_id), action: "set_payer", paid_by: payer }),
            });
            _toast(`👤 Zmieniono płatnika dla ${items.length} pozycji`);
            if (window.AlfredLedger?.loadVehiclesPanel) await window.AlfredLedger.loadVehiclesPanel();
          },
        },
        {
          key: "veh_sec_bulk",
          label: "📂 Przenieś sekcję",
          variant: "btn-secondary",
          run: async (items) => {
            const sec = window.prompt("Docelowa sekcja (purchases = Zakupy / bills = Opłaty / vehicles = Pojazdy):", "purchases");
            if (!sec) return;
            await _apiJson("/api/expenses/bulk", {
              method: "POST",
              body: JSON.stringify({ expense_ids: items.map((x) => x.expense_id), action: "set_section", expense_section: sec }),
            });
            _toast(`📂 Przeniesiono ${items.length} pozycji`);
            if (window.AlfredLedger?.loadVehiclesPanel) await window.AlfredLedger.loadVehiclesPanel();
          },
        },
        {
          key: "veh_del_bulk",
          label: "🗑️ Usuń zaznaczone",
          variant: "btn-danger",
          confirm: (items) => `Trwale usunąć ${items.length} kosztów pojazdów?`,
          run: async (items) => {
            await _apiJson("/api/expenses/bulk", {
              method: "POST",
              body: JSON.stringify({ expense_ids: items.map((x) => x.expense_id), action: "delete" }),
            });
            _toast(`🗑️ Usunięto: ${items.length}`);
            if (window.AlfredLedger?.loadVehiclesPanel) await window.AlfredLedger.loadVehiclesPanel();
          },
        },
      ],
    });

    // 32. Learned Product Classifier Dictionary (#prod-clf-dict-tbody)
    attachServerDatePresets({
      container: "prod-clf-dict-date-presets",
      fromInput: "prod-clf-dict-date-from",
      toInput: "prod-clf-dict-date-to",
      target: "#prod-clf-dict-tbody",
      onApply: () => window.AlfredLedger?.loadProductClassifierDictionary?.(),
    });
    enhanceList({
      id: "prod-clf-dict-tbody",
      showSearch: false,
      showDatePresets: false,
      externalSort: true,
      lazyPageSize: 0,
      targetPicker: "purchase_category",
      targetPickerTitle: "Docelowa kategoria dla zaznaczonych wzorców",
      extractItem: (tr) => {
        const norm = tr.dataset.normName || "";
        return norm ? { id: norm, norm_name: norm, raw_name: tr.dataset.rawName || norm } : null;
      },
      actions: [
        {
          key: "prod_clf_set_cat",
          label: "📌 Zmień kategorię",
          variant: "btn-primary",
          requireTarget: true,
          requireTargetMsg: "Wybierz docelową kategorię produktu na liście obok",
          run: async (items, { targetValue }) => {
            const r = await _apiJson("/api/shopping/classifier/examples/bulk", {
              method: "POST",
              body: JSON.stringify({
                action: "set_category",
                category: targetValue,
                norm_names: items.map((x) => x.norm_name),
              }),
            });
            _toast(`📌 Zmieniono kategorię i dotrenowano ML dla ${r.changed ?? items.length} wzorców`);
            if (window.AlfredLedger?.loadShoppingAnalyticsPanel) await window.AlfredLedger.loadShoppingAnalyticsPanel();
          },
        },
        {
          key: "prod_clf_mark_manual",
          label: "🔒 Zatwierdź jako ręczne",
          variant: "btn-secondary",
          title: "Oznacza wzorce jako ręczne (chroni przed nadpisaniem przez Gemini)",
          run: async (items) => {
            const r = await _apiJson("/api/shopping/classifier/examples/bulk", {
              method: "POST",
              body: JSON.stringify({
                action: "mark_manual",
                norm_names: items.map((x) => x.norm_name),
              }),
            });
            _toast(`🔒 Oznaczono jako ręczne: ${r.changed ?? items.length}`);
            if (window.AlfredLedger?.loadProductClassifierDictionary) await window.AlfredLedger.loadProductClassifierDictionary();
            if (window.AlfredLedger?.loadProductClassifierPanel) await window.AlfredLedger.loadProductClassifierPanel();
          },
        },
        {
          key: "prod_clf_del",
          label: "🗑️ Usuń zaznaczone",
          variant: "btn-danger",
          confirm: (items) => `Usunąć ${items.length} zaznaczonych wzorców ze słownika i przetrenować lokalny klasyfikator?`,
          run: async (items) => {
            const r = await _apiJson("/api/shopping/classifier/examples/bulk", {
              method: "POST",
              body: JSON.stringify({
                action: "delete",
                norm_names: items.map((x) => x.norm_name),
              }),
            });
            _toast(`🗑️ Usunięto wzorców: ${r.changed ?? items.length}`);
            if (window.AlfredLedger?.loadShoppingAnalyticsPanel) await window.AlfredLedger.loadShoppingAnalyticsPanel();
          },
        },
      ],
    });

    // 33. Pantry & Consumption Forecasting (#pantry-products-tbody)
    enhanceList({
      id: "pantry-products-tbody",
      showSearch: false,
      showDatePresets: true,
      externalFilter: true,
      externalSort: true,
      lazyPageSize: 0,
      dateCol: 2, // Ostatni zakup
      targetPicker: "pantry_pattern",
      targetPickerTitle: "Docelowy typ zakupu dla zaznaczonych produktów spiżarni",
      extractItem: (tr) => {
        const id = Number(tr.dataset.pantryId || 0);
        return id ? { id: String(id), product_id: id } : null;
      },
      actions: [
        {
          key: "pantry_add_shop",
          label: "🛒 +Lista zakupów",
          variant: "btn-primary",
          run: async (items) => {
            const r = await _apiJson("/api/pantry/products/bulk", {
              method: "POST",
              body: JSON.stringify({ action: "add_to_shopping", product_ids: items.map((x) => x.product_id) }),
            });
            _toast(`🛒 Dodano na Listę zakupów: ${r.changed ?? items.length}`);
          },
        },
        {
          key: "pantry_set_pat",
          label: "💾 Zmień typ zakupu",
          variant: "btn-secondary",
          requireTarget: true,
          run: async (items, { targetValue }) => {
            const r = await _apiJson("/api/pantry/products/bulk", {
              method: "POST",
              body: JSON.stringify({
                action: "set_pattern",
                purchase_pattern: targetValue,
                product_ids: items.map((x) => x.product_id),
              }),
            });
            _toast(`💾 Zmieniono typ zakupu dla ${r.changed ?? items.length} produktów`);
            if (window.AlfredLedger?.loadPantryPanel) await window.AlfredLedger.loadPantryPanel();
          },
        },
        {
          key: "pantry_mute",
          label: "🔕 Wycisz",
          variant: "btn-secondary",
          run: async (items) => {
            const r = await _apiJson("/api/pantry/products/bulk", {
              method: "POST",
              body: JSON.stringify({ action: "mute", product_ids: items.map((x) => x.product_id) }),
            });
            _toast(`🔕 Wyciszono: ${r.changed ?? items.length}`);
            if (window.AlfredLedger?.loadPantryPanel) await window.AlfredLedger.loadPantryPanel();
          },
        },
        {
          key: "pantry_unmute",
          label: "🔔 Wznów",
          variant: "btn-secondary",
          run: async (items) => {
            const r = await _apiJson("/api/pantry/products/bulk", {
              method: "POST",
              body: JSON.stringify({ action: "unmute", product_ids: items.map((x) => x.product_id) }),
            });
            _toast(`🔔 Wznowiono śledzenie: ${r.changed ?? items.length}`);
            if (window.AlfredLedger?.loadPantryPanel) await window.AlfredLedger.loadPantryPanel();
          },
        },
        {
          key: "pantry_del",
          label: "🗑️ Usuń zaznaczone",
          variant: "btn-danger",
          confirm: (items) => `Usunąć ${items.length} zaznaczonych produktów z prognozy spiżarni?`,
          run: async (items) => {
            const r = await _apiJson("/api/pantry/products/bulk", {
              method: "POST",
              body: JSON.stringify({ action: "delete", product_ids: items.map((x) => x.product_id) }),
            });
            _toast(`🗑️ Usunięto ze spiżarni: ${r.changed ?? items.length}`);
            if (window.AlfredLedger?.loadPantryPanel) await window.AlfredLedger.loadPantryPanel();
          },
        },
      ],
    });

    // 34. Domain Agent Proposals (#agent-proposals-list)
    enhanceList({
      id: "agent-proposals-list",
      itemSelector: ":scope > .home-att-row",
      showSearch: true,
      showDatePresets: true,
      searchPlaceholder: "🔎 Filtruj propozycje agentów (tytuł, szczegóły, agent, typ)…",
      extractItem: (el) => {
        const id = Number(el.dataset.proposalId || 0);
        return id ? { id: String(id), proposal_id: id } : null;
      },
      extractDateMs: (el) => parseAnyDateMs(el.dataset.calDate || el.textContent || ""),
      actions: [
        {
          key: "agent_prop_accept",
          label: "✓ Zatwierdź zaznaczone",
          variant: "btn-primary",
          run: async (items) => {
            const r = await _apiJson("/api/agents/proposals/bulk", {
              method: "POST",
              body: JSON.stringify({ action: "accept", proposal_ids: items.map((x) => x.proposal_id) }),
            });
            _toast(`✅ Zatwierdzono i wykonano propozycje: ${r.resolved ?? items.length}`);
            if (window.AlfredWorkspace?.loadDomainAgentsPanel) await window.AlfredWorkspace.loadDomainAgentsPanel();
          },
        },
        {
          key: "agent_prop_dismiss",
          label: "✖ Odrzuć zaznaczone",
          variant: "btn-secondary",
          run: async (items) => {
            const r = await _apiJson("/api/agents/proposals/bulk", {
              method: "POST",
              body: JSON.stringify({ action: "dismiss", proposal_ids: items.map((x) => x.proposal_id) }),
            });
            _toast(`✖ Odrzucono propozycje: ${r.resolved ?? items.length}`);
            if (window.AlfredWorkspace?.loadDomainAgentsPanel) await window.AlfredWorkspace.loadDomainAgentsPanel();
          },
        },
        {
          key: "agent_prop_delete",
          label: "🗑️ Usuń zaznaczone",
          variant: "btn-danger",
          confirm: (items) => `Trwale usunąć ${items.length} zaznaczonych propozycji agentów?`,
          run: async (items) => {
            const r = await _apiJson("/api/agents/proposals/bulk", {
              method: "POST",
              body: JSON.stringify({ action: "delete", proposal_ids: items.map((x) => x.proposal_id) }),
            });
            _toast(`🗑️ Usunięto propozycji: ${r.resolved ?? items.length}`);
            if (window.AlfredWorkspace?.loadDomainAgentsPanel) await window.AlfredWorkspace.loadDomainAgentsPanel();
          },
        },
      ],
    });

    // 35–36. Domain Agents Event Bus & Runs History (unified search + 6 date presets)
    enhanceList({
      id: "agent-events-tbody",
      showSearch: true,
      showDatePresets: true,
      dateCol: 0,
      searchPlaceholder: "🔎 Filtruj zdarzenia Event Bus (typ, źródło, zakres)…",
    });
    enhanceList({
      id: "agent-runs-tbody",
      showSearch: true,
      showDatePresets: true,
      dateCol: 0,
      searchPlaceholder: "🔎 Filtruj przebiegi agentów (agent, wyzwalacz, wynik)…",
    });

    // 24–27. Audit Tables (read-only unified search + 6 date presets)
    enhanceList({
      id: "audit-vault-tbody",
      showSearch: true,
      showDatePresets: true,
      dateCol: 0,
      searchPlaceholder: "🔎 Filtruj audyt sejfów (kto, sejf, cel)…",
    });
    enhanceList({
      id: "audit-egress-tbody",
      showSearch: true,
      showDatePresets: true,
      dateCol: 0,
      searchPlaceholder: "🔎 Filtruj wyjścia do chmury (model, cel, status)…",
    });
    enhanceList({
      id: "audit-actions-tbody",
      showSearch: true,
      showDatePresets: true,
      dateCol: 0,
      searchPlaceholder: "🔎 Filtruj akcje HA i blokady (kto, narzędzie, wynik)…",
    });
    enhanceList({
      id: "audit-jobs-tbody",
      showSearch: true,
      showDatePresets: true,
      dateCol: 2, // Start timestamp column
      searchPlaceholder: "🔎 Filtruj zadania Dreaming (typ, status, statystyki)…",
    });

    // Activate "Wszyscy" + Multi-Select popovers across all filter <select> controls
    initAllMultiFilters();
    // Activate clickable Polish-aware column sorting on every remaining <table>
    initAllTableSorting();
    // Ensure all date / datetime-local / month inputs render strictly in app locale (never US m/d/y)
    initLocaleDateInputs();
  }

  // ---------------------------------------------------------------------------
  // UNIVERSAL LOCALE-AWARE DATE / DATETIME / MONTH PICKER ENGINE
  // Eliminates browser-UI American mm/dd/yyyy masks in Safari/Chrome regardless
  // of OS UI language while keeping underlying ISO .value contracts 100% intact.
  // ---------------------------------------------------------------------------

  const LOCALE_DATE_SELECTOR = 'input[type="date"], input[type="datetime-local"], input[type="month"]';
  const localeDateRegistry = new WeakMap();
  const nativeInputValDesc = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value");
  let localeDateObserverStarted = false;
  let sharedCalPop = null;
  let sharedCalState = null;

  function getAppLocale() {
    if (typeof window.getAppLocale === "function") return window.getAppLocale();
    const docLang = (document.documentElement && document.documentElement.lang || "").trim();
    if (docLang) {
      if (docLang.toLowerCase() === "pl") return "pl-PL";
      return docLang;
    }
    return (typeof navigator !== "undefined" && navigator.language && navigator.language.trim()) || "pl-PL";
  }

  function _getLocaleDateMeta() {
    const loc = getAppLocale();
    const isPl = loc.toLowerCase().startsWith("pl");
    let order = ["day", "month", "year"];
    let sep = ".";
    try {
      const parts = new Intl.DateTimeFormat(loc, { day: "2-digit", month: "2-digit", year: "numeric" }).formatToParts(
        new Date(2026, 11, 29, 12, 0, 0)
      );
      const ord = [];
      for (const pt of parts) {
        if (pt.type === "day" || pt.type === "month" || pt.type === "year") ord.push(pt.type);
        else if (pt.type === "literal" && ord.length === 1 && pt.value.trim()) sep = pt.value.trim();
      }
      if (ord.length === 3) order = ord;
    } catch {}

    let firstDay = 1; // Monday (ISO / Europe / Poland)
    try {
      if (typeof Intl.Locale === "function") {
        const il = new Intl.Locale(loc);
        const wi = typeof il.getWeekInfo === "function" ? il.getWeekInfo() : il.weekInfo;
        if (wi && (wi.firstDay === 7 || wi.firstDay === 1 || wi.firstDay === 6)) {
          firstDay = wi.firstDay;
        }
      } else if (/^en-US\b/i.test(loc)) {
        firstDay = 7;
      }
    } catch {}

    const monthLong = [];
    const monthShort = [];
    const fmtML = new Intl.DateTimeFormat(loc, { month: "long" });
    const fmtMS = new Intl.DateTimeFormat(loc, { month: "short" });
    for (let mo = 0; mo < 12; mo++) {
      const refD = new Date(2026, mo, 15, 12, 0, 0);
      const ml = fmtML.format(refD);
      const ms = fmtMS.format(refD).replace(/\.$/, "");
      monthLong.push(ml.charAt(0).toUpperCase() + ml.slice(1));
      monthShort.push(ms.charAt(0).toUpperCase() + ms.slice(1));
    }

    // Weekday headers ordered according to firstDay (1=Mon..7=Sun)
    // 2026-01-05 is Monday
    const weekdays = [];
    const fmtWd = new Intl.DateTimeFormat(loc, { weekday: "short" });
    const startOffset = firstDay === 7 ? -1 : firstDay === 6 ? -2 : 0;
    for (let i = 0; i < 7; i++) {
      const d = new Date(2026, 0, 5 + startOffset + i, 12, 0, 0);
      let lbl = fmtWd.format(d).replace(/\.$/, "");
      if (lbl.length > 3) lbl = lbl.slice(0, 2);
      weekdays.push(lbl.charAt(0).toUpperCase() + lbl.slice(1));
    }

    const tokenLabel = (t) => {
      if (t === "day") return "dd";
      if (t === "month") return "mm";
      return isPl ? "rrrr" : "yyyy";
    };
    const datePlaceholder = order.map(tokenLabel).join(sep);
    const dtPlaceholder = isPl ? `${datePlaceholder}, gg:mm` : `${datePlaceholder}, hh:mm`;
    const monthPlaceholder = isPl ? "mm.rrrr" : "mm/yyyy";

    return {
      locale: loc,
      isPl,
      order,
      sep,
      firstDay,
      monthLong,
      monthShort,
      weekdays,
      datePlaceholder,
      dtPlaceholder,
      monthPlaceholder,
    };
  }

  function _pad2(n) {
    return String(n).padStart(2, "0");
  }

  function _validYmd(y, m, d) {
    if (!Number.isInteger(y) || !Number.isInteger(m) || !Number.isInteger(d)) return false;
    if (y < 1900 || y > 2199 || m < 1 || m > 12 || d < 1 || d > 31) return false;
    const dt = new Date(y, m - 1, d, 12, 0, 0);
    return dt.getFullYear() === y && dt.getMonth() === m - 1 && dt.getDate() === d;
  }

  function formatIsoToLocale(isoVal, kind) {
    const raw = String(isoVal || "").trim();
    if (!raw) return "";
    const meta = _getLocaleDateMeta();
    if (kind === "month") {
      const m = raw.match(/^(\d{4})-(\d{2})/);
      if (!m) return raw;
      const y = Number(m[1]);
      const mo = Number(m[2]);
      if (mo < 1 || mo > 12) return raw;
      try {
        const s = new Intl.DateTimeFormat(meta.locale, { month: "long", year: "numeric" }).format(new Date(y, mo - 1, 1, 12, 0, 0));
        return s.charAt(0).toUpperCase() + s.slice(1);
      } catch {
        return `${_pad2(mo)}${meta.sep}${y}`;
      }
    }
    if (kind === "datetime-local") {
      const m = raw.match(/^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2}))?/);
      if (!m) return raw;
      const y = Number(m[1]);
      const mo = Number(m[2]);
      const dy = Number(m[3]);
      const hr = m[4] != null ? Number(m[4]) : 0;
      const mi = m[5] != null ? Number(m[5]) : 0;
      if (!_validYmd(y, mo, dy)) return raw;
      try {
        const d = new Date(y, mo - 1, dy, hr, mi, 0);
        const datePart = new Intl.DateTimeFormat(meta.locale, { day: "2-digit", month: "2-digit", year: "numeric" }).format(d);
        return `${datePart}, ${_pad2(hr)}:${_pad2(mi)}`;
      } catch {
        return `${_pad2(dy)}.${_pad2(mo)}.${y}, ${_pad2(hr)}:${_pad2(mi)}`;
      }
    }
    // kind === "date"
    const m = raw.match(/^(\d{4})-(\d{2})-(\d{2})/);
    if (!m) return raw;
    const y = Number(m[1]);
    const mo = Number(m[2]);
    const dy = Number(m[3]);
    if (!_validYmd(y, mo, dy)) return raw;
    try {
      return new Intl.DateTimeFormat(meta.locale, { day: "2-digit", month: "2-digit", year: "numeric" }).format(
        new Date(y, mo - 1, dy, 12, 0, 0)
      );
    } catch {
      return `${_pad2(dy)}.${_pad2(mo)}.${y}`;
    }
  }

  function parseLocaleToIso(text, kind, prevIso) {
    const raw = String(text || "").trim();
    if (!raw) return { ok: true, iso: "" };
    const meta = _getLocaleDateMeta();

    if (kind === "month") {
      // ISO YYYY-MM
      const isoM = raw.match(/^(\d{4})[-./](\d{1,2})$/);
      if (isoM) {
        const y = Number(isoM[1]);
        const mo = Number(isoM[2]);
        if (y >= 1900 && y <= 2199 && mo >= 1 && mo <= 12) return { ok: true, iso: `${y}-${_pad2(mo)}` };
      }
      // MM.YYYY or MM/YYYY or MM-YYYY
      const myM = raw.match(/^(\d{1,2})[./-](\d{4})$/);
      if (myM) {
        const mo = Number(myM[1]);
        const y = Number(myM[2]);
        if (y >= 1900 && y <= 2199 && mo >= 1 && mo <= 12) return { ok: true, iso: `${y}-${_pad2(mo)}` };
      }
      // Localized month name + year (e.g. "grudzień 2026", "gru 2026")
      const nameM = raw.match(/^([^\d\s]+)\s+(\d{4})$/);
      if (nameM) {
        const tok = nameM[1].toLowerCase().replace(/\.$/, "");
        const y = Number(nameM[2]);
        if (y >= 1900 && y <= 2199) {
          for (let i = 0; i < 12; i++) {
            const fl = meta.monthLong[i].toLowerCase();
            const fs = meta.monthShort[i].toLowerCase();
            if (fl === tok || fs === tok || (tok.length >= 3 && fl.startsWith(tok))) {
              return { ok: true, iso: `${y}-${_pad2(i + 1)}` };
            }
          }
        }
      }
      return { ok: false, iso: "" };
    }

    // Helper: parse a date portion into {y, m, d}
    const parseDatePart = (ds) => {
      const s = ds.trim();
      // ISO YYYY-MM-DD
      const iso = s.match(/^(\d{4})-(\d{1,2})-(\d{1,2})$/);
      if (iso) {
        const y = Number(iso[1]);
        const mo = Number(iso[2]);
        const dy = Number(iso[3]);
        return _validYmd(y, mo, dy) ? { y, m: mo, d: dy } : null;
      }
      // Compact 8 digits according to locale order (e.g. 29122026 in pl-PL)
      const digits8 = s.match(/^(\d{8})$/);
      if (digits8) {
        const a = digits8[1];
        let y = 0;
        let mo = 0;
        let dy = 0;
        if (meta.order[0] === "year") {
          y = Number(a.slice(0, 4));
          mo = Number(a.slice(4, 6));
          dy = Number(a.slice(6, 8));
        } else if (meta.order[0] === "month") {
          mo = Number(a.slice(0, 2));
          dy = Number(a.slice(2, 4));
          y = Number(a.slice(4, 8));
        } else {
          dy = Number(a.slice(0, 2));
          mo = Number(a.slice(2, 4));
          y = Number(a.slice(4, 8));
        }
        return _validYmd(y, mo, dy) ? { y, m: mo, d: dy } : null;
      }
      // Delimited parts (., /, -) following locale order (day-month-year for pl-PL)
      const parts = s.match(/^(\d{1,4})[./-](\d{1,2})[./-](\d{1,4})$/);
      if (parts) {
        const p1 = Number(parts[1]);
        const p2 = Number(parts[2]);
        const p3 = Number(parts[3]);
        // Explicit 4-digit year first -> Y-M-D
        if (parts[1].length === 4) {
          return _validYmd(p1, p2, p3) ? { y: p1, m: p2, d: p3 } : null;
        }
        const y = parts[3].length === 2 ? (p3 >= 70 ? 1900 + p3 : 2000 + p3) : p3;
        if (meta.order[0] === "month") {
          return _validYmd(y, p1, p2) ? { y, m: p1, d: p2 } : null;
        }
        return _validYmd(y, p2, p1) ? { y, m: p2, d: p1 } : null;
      }
      return null;
    };

    if (kind === "datetime-local") {
      const mDt = raw.match(/^(.+?)(?:[T,\s]+(\d{1,2}):(\d{2})(?::\d{2})?)$/);
      if (mDt) {
        const dp = parseDatePart(mDt[1]);
        const hr = Number(mDt[2]);
        const mi = Number(mDt[3]);
        if (dp && hr >= 0 && hr <= 23 && mi >= 0 && mi <= 59) {
          return { ok: true, iso: `${dp.y}-${_pad2(dp.m)}-${_pad2(dp.d)}T${_pad2(hr)}:${_pad2(mi)}` };
        }
        return { ok: false, iso: "" };
      }
      // Date only entered into datetime-local -> keep previous HH:MM or default 09:00
      const dpOnly = parseDatePart(raw);
      if (dpOnly) {
        const prevTime = String(prevIso || "").match(/T(\d{2}:\d{2})/);
        const hhmm = prevTime ? prevTime[1] : "09:00";
        return { ok: true, iso: `${dpOnly.y}-${_pad2(dpOnly.m)}-${_pad2(dpOnly.d)}T${hhmm}` };
      }
      return { ok: false, iso: "" };
    }

    const dp = parseDatePart(raw);
    if (dp) return { ok: true, iso: `${dp.y}-${_pad2(dp.m)}-${_pad2(dp.d)}` };
    return { ok: false, iso: "" };
  }

  function _ensureSharedCalPop() {
    if (sharedCalPop && document.body.contains(sharedCalPop)) return sharedCalPop;
    sharedCalPop = document.createElement("div");
    sharedCalPop.id = "uni-locale-cal-pop";
    sharedCalPop.className = "uni-cal-pop hidden";
    sharedCalPop.setAttribute("role", "dialog");
    sharedCalPop.setAttribute("aria-label", "Wybór daty");
    document.body.appendChild(sharedCalPop);

    document.addEventListener("mousedown", (e) => {
      if (!sharedCalPop || sharedCalPop.classList.contains("hidden")) return;
      if (sharedCalPop.contains(e.target)) return;
      if (sharedCalState && sharedCalState.wrap && sharedCalState.wrap.contains(e.target)) return;
      if (sharedCalState && typeof sharedCalState.commitDisplayText === "function") {
        sharedCalState.commitDisplayText(true);
      }
      _closeSharedCalPop(false);
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && sharedCalPop && !sharedCalPop.classList.contains("hidden")) {
        e.stopPropagation();
        _closeSharedCalPop(true);
      }
    });
    window.addEventListener("resize", () => {
      if (sharedCalPop && !sharedCalPop.classList.contains("hidden")) _positionSharedCalPop();
    });
    window.addEventListener(
      "scroll",
      () => {
        if (sharedCalPop && !sharedCalPop.classList.contains("hidden")) _positionSharedCalPop();
      },
      true
    );
    return sharedCalPop;
  }

  function _closeSharedCalPop(returnFocus) {
    if (!sharedCalPop) return;
    sharedCalPop.classList.add("hidden");
    const prev = sharedCalState;
    sharedCalState = null;
    if (prev && prev.btn) prev.btn.setAttribute("aria-expanded", "false");
    if (returnFocus && prev && prev.display && document.contains(prev.display)) {
      prev.display.focus();
    }
  }

  function _positionSharedCalPop() {
    if (!sharedCalPop || !sharedCalState || !sharedCalState.wrap) return;
    if (!document.contains(sharedCalState.wrap)) {
      _closeSharedCalPop(false);
      return;
    }
    const rect = sharedCalState.wrap.getBoundingClientRect();
    const vw = window.innerWidth || document.documentElement.clientWidth || 1024;
    const vh = window.innerHeight || document.documentElement.clientHeight || 768;
    const popW = Math.min(286, vw - 16);
    sharedCalPop.style.width = `${popW}px`;
    const popH = sharedCalPop.offsetHeight || 310;

    let top = rect.bottom + 6;
    if (top + popH > vh - 8 && rect.top - popH - 6 >= 8) {
      top = rect.top - popH - 6;
    } else if (top + popH > vh - 8) {
      top = Math.max(8, vh - popH - 8);
    }
    let left = rect.left;
    if (left + popW > vw - 8) left = vw - popW - 8;
    if (left < 8) left = 8;
    sharedCalPop.style.top = `${Math.round(top)}px`;
    sharedCalPop.style.left = `${Math.round(left)}px`;
  }

  function _renderSharedCalPop() {
    if (!sharedCalPop || !sharedCalState) return;
    const st = sharedCalState;
    const meta = _getLocaleDateMeta();
    const now = new Date();
    const todayY = now.getFullYear();
    const todayM = now.getMonth();
    const todayD = now.getDate();

    const curIso = nativeInputValDesc ? nativeInputValDesc.get.call(st.native) : st.native.value;
    let selY = null;
    let selM = null;
    let selD = null;
    if (st.kind === "month") {
      const mm = String(curIso || "").match(/^(\d{4})-(\d{2})/);
      if (mm) {
        selY = Number(mm[1]);
        selM = Number(mm[2]) - 1;
      }
    } else {
      const dm = String(curIso || "").match(/^(\d{4})-(\d{2})-(\d{2})/);
      if (dm) {
        selY = Number(dm[1]);
        selM = Number(dm[2]) - 1;
        selD = Number(dm[3]);
      }
    }

    const minYear = Math.min(2005, st.viewYear - 10);
    const maxYear = Math.max(todayY + 10, st.viewYear + 10);
    let yearOpts = "";
    for (let y = minYear; y <= maxYear; y++) {
      yearOpts += `<option value="${y}"${y === st.viewYear ? " selected" : ""}>${y}</option>`;
    }

    if (st.kind === "month") {
      const cells = meta.monthShort
        .map((lbl, idx) => {
          const isSel = selY === st.viewYear && selM === idx;
          const isToday = todayY === st.viewYear && todayM === idx;
          return `<button type="button" class="uni-cal-month-cell${isSel ? " is-selected" : ""}${isToday ? " is-today" : ""}" data-cal-pick-month="${idx}">${_esc(lbl)}</button>`;
        })
        .join("");

      sharedCalPop.innerHTML = `
        <div class="uni-cal-head">
          <button type="button" class="uni-cal-nav" data-cal-nav="prev-year" title="Poprzedni rok">‹</button>
          <div class="uni-cal-selectors">
            <select class="uni-cal-year-sel" aria-label="Rok">${yearOpts}</select>
          </div>
          <button type="button" class="uni-cal-nav" data-cal-nav="next-year" title="Następny rok">›</button>
        </div>
        <div class="uni-cal-month-grid">${cells}</div>
        <div class="uni-cal-foot">
          <button type="button" class="btn btn-secondary btn-xs" data-cal-act="today">Bieżący miesiąc</button>
          <button type="button" class="btn btn-ghost btn-xs" data-cal-act="clear">Wyczyść</button>
        </div>
      `;
    } else {
      let monthOpts = "";
      for (let mo = 0; mo < 12; mo++) {
        monthOpts += `<option value="${mo}"${mo === st.viewMonth ? " selected" : ""}>${_esc(meta.monthLong[mo])}</option>`;
      }

      const wdHtml = meta.weekdays.map((w) => `<span class="uni-cal-wd">${_esc(w)}</span>`).join("");

      const firstOfMonth = new Date(st.viewYear, st.viewMonth, 1, 12, 0, 0);
      const jsDow = firstOfMonth.getDay(); // 0=Sun..6=Sat
      const firstColDow = meta.firstDay === 7 ? 0 : meta.firstDay === 6 ? 6 : 1;
      const leading = (jsDow - firstColDow + 7) % 7;
      const startDate = new Date(st.viewYear, st.viewMonth, 1 - leading, 12, 0, 0);

      let dayBtns = "";
      for (let i = 0; i < 42; i++) {
        const d = new Date(startDate.getFullYear(), startDate.getMonth(), startDate.getDate() + i, 12, 0, 0);
        const dy = d.getFullYear();
        const dm = d.getMonth();
        const dd = d.getDate();
        const iso = `${dy}-${_pad2(dm + 1)}-${_pad2(dd)}`;
        const outside = dm !== st.viewMonth;
        const isToday = dy === todayY && dm === todayM && dd === todayD;
        const isSel = selY === dy && selM === dm && selD === dd;
        const isWknd = d.getDay() === 0 || d.getDay() === 6;
        dayBtns += `<button type="button" class="uni-cal-day${outside ? " is-outside" : ""}${isToday ? " is-today" : ""}${isSel ? " is-selected" : ""}${isWknd ? " is-weekend" : ""}" data-cal-day="${iso}">${dd}</button>`;
      }

      let timeBarHtml = "";
      if (st.kind === "datetime-local") {
        let hrOpts = "";
        for (let h = 0; h < 24; h++) {
          hrOpts += `<option value="${_pad2(h)}"${h === st.hour ? " selected" : ""}>${_pad2(h)}</option>`;
        }
        let minOpts = "";
        for (let m = 0; m < 60; m++) {
          minOpts += `<option value="${_pad2(m)}"${m === st.minute ? " selected" : ""}>${_pad2(m)}</option>`;
        }
        timeBarHtml = `
          <div class="uni-cal-time-row">
            <span class="uni-cal-time-lbl">🕒 Godzina (24h):</span>
            <select class="uni-cal-time-sel" data-cal-time="hour" aria-label="Godzina">${hrOpts}</select>
            <span class="uni-cal-time-sep">:</span>
            <select class="uni-cal-time-sel" data-cal-time="minute" aria-label="Minuta">${minOpts}</select>
          </div>
        `;
      }

      sharedCalPop.innerHTML = `
        <div class="uni-cal-head">
          <button type="button" class="uni-cal-nav" data-cal-nav="prev-year" title="Poprzedni rok">«</button>
          <button type="button" class="uni-cal-nav" data-cal-nav="prev-month" title="Poprzedni miesiąc">‹</button>
          <div class="uni-cal-selectors">
            <select class="uni-cal-month-sel" aria-label="Miesiąc">${monthOpts}</select>
            <select class="uni-cal-year-sel" aria-label="Rok">${yearOpts}</select>
          </div>
          <button type="button" class="uni-cal-nav" data-cal-nav="next-month" title="Następny miesiąc">›</button>
          <button type="button" class="uni-cal-nav" data-cal-nav="next-year" title="Następny rok">»</button>
        </div>
        <div class="uni-cal-weekdays">${wdHtml}</div>
        <div class="uni-cal-grid">${dayBtns}</div>
        ${timeBarHtml}
        <div class="uni-cal-foot">
          <button type="button" class="btn btn-secondary btn-xs" data-cal-act="today">${st.kind === "datetime-local" ? "Teraz" : "Dzisiaj"}</button>
          ${st.kind === "datetime-local" ? '<button type="button" class="btn btn-primary btn-xs" data-cal-act="done">Gotowe</button>' : ""}
          <button type="button" class="btn btn-ghost btn-xs" data-cal-act="clear">Wyczyść</button>
        </div>
      `;
    }

    // Wire popover controls
    sharedCalPop.querySelectorAll("[data-cal-nav]").forEach((b) => {
      b.addEventListener("click", (e) => {
        e.preventDefault();
        const dir = b.getAttribute("data-cal-nav");
        if (dir === "prev-year") st.viewYear -= 1;
        else if (dir === "next-year") st.viewYear += 1;
        else if (dir === "prev-month") {
          st.viewMonth -= 1;
          if (st.viewMonth < 0) {
            st.viewMonth = 11;
            st.viewYear -= 1;
          }
        } else if (dir === "next-month") {
          st.viewMonth += 1;
          if (st.viewMonth > 11) {
            st.viewMonth = 0;
            st.viewYear += 1;
          }
        }
        _renderSharedCalPop();
      });
    });

    const moSel = sharedCalPop.querySelector(".uni-cal-month-sel");
    if (moSel) {
      moSel.addEventListener("change", () => {
        st.viewMonth = Number(moSel.value);
        _renderSharedCalPop();
      });
    }
    const yrSel = sharedCalPop.querySelector(".uni-cal-year-sel");
    if (yrSel) {
      yrSel.addEventListener("change", () => {
        st.viewYear = Number(yrSel.value);
        _renderSharedCalPop();
      });
    }

    sharedCalPop.querySelectorAll("[data-cal-day]").forEach((b) => {
      b.addEventListener("click", (e) => {
        e.preventDefault();
        const dayIso = b.getAttribute("data-cal-day") || "";
        if (st.kind === "datetime-local") {
          const val = `${dayIso}T${_pad2(st.hour)}:${_pad2(st.minute)}`;
          st.commitIso(val, true);
          const p = dayIso.split("-").map(Number);
          if (p.length === 3) {
            st.viewYear = p[0];
            st.viewMonth = p[1] - 1;
          }
          _renderSharedCalPop();
        } else {
          st.commitIso(dayIso, true);
          _closeSharedCalPop(true);
        }
      });
    });

    sharedCalPop.querySelectorAll("[data-cal-pick-month]").forEach((b) => {
      b.addEventListener("click", (e) => {
        e.preventDefault();
        const mIdx = Number(b.getAttribute("data-cal-pick-month"));
        st.commitIso(`${st.viewYear}-${_pad2(mIdx + 1)}`, true);
        _closeSharedCalPop(true);
      });
    });

    sharedCalPop.querySelectorAll("[data-cal-time]").forEach((sel) => {
      sel.addEventListener("change", () => {
        const which = sel.getAttribute("data-cal-time");
        if (which === "hour") st.hour = Number(sel.value);
        else st.minute = Number(sel.value);
        const cur = nativeInputValDesc ? nativeInputValDesc.get.call(st.native) : st.native.value;
        const baseDay = (String(cur || "").match(/^(\d{4}-\d{2}-\d{2})/) || [])[1] || `${todayY}-${_pad2(todayM + 1)}-${_pad2(todayD)}`;
        st.commitIso(`${baseDay}T${_pad2(st.hour)}:${_pad2(st.minute)}`, true);
      });
    });

    sharedCalPop.querySelectorAll("[data-cal-act]").forEach((b) => {
      b.addEventListener("click", (e) => {
        e.preventDefault();
        const act = b.getAttribute("data-cal-act");
        if (act === "clear") {
          st.commitIso("", true);
          _closeSharedCalPop(true);
        } else if (act === "done") {
          _closeSharedCalPop(true);
        } else if (act === "today") {
          const n = new Date();
          if (st.kind === "month") {
            st.commitIso(`${n.getFullYear()}-${_pad2(n.getMonth() + 1)}`, true);
          } else if (st.kind === "datetime-local") {
            st.hour = n.getHours();
            st.minute = n.getMinutes();
            st.viewYear = n.getFullYear();
            st.viewMonth = n.getMonth();
            st.commitIso(`${n.getFullYear()}-${_pad2(n.getMonth() + 1)}-${_pad2(n.getDate())}T${_pad2(st.hour)}:${_pad2(st.minute)}`, true);
          } else {
            st.commitIso(`${n.getFullYear()}-${_pad2(n.getMonth() + 1)}-${_pad2(n.getDate())}`, true);
          }
          _closeSharedCalPop(true);
        }
      });
    });

    _positionSharedCalPop();
  }

  function _openSharedCalPop(entry) {
    if (!entry || entry.native.disabled) return;
    const pop = _ensureSharedCalPop();
    const curIso = nativeInputValDesc ? nativeInputValDesc.get.call(entry.native) : entry.native.value;
    const now = new Date();
    let viewYear = now.getFullYear();
    let viewMonth = now.getMonth();
    let hour = entry.kind === "datetime-local" ? now.getHours() : 9;
    let minute = entry.kind === "datetime-local" ? Math.floor(now.getMinutes() / 5) * 5 : 0;

    const m = String(curIso || "").match(/^(\d{4})-(\d{2})(?:-(\d{2}))?(?:[T ](\d{2}):(\d{2}))?/);
    if (m) {
      viewYear = Number(m[1]);
      viewMonth = Math.max(0, Math.min(11, Number(m[2]) - 1));
      if (m[4] != null && m[5] != null) {
        hour = Number(m[4]);
        minute = Number(m[5]);
      }
    }

    if (sharedCalState && sharedCalState.btn && sharedCalState.btn !== entry.btn) {
      sharedCalState.btn.setAttribute("aria-expanded", "false");
    }
    sharedCalState = {
      native: entry.native,
      wrap: entry.wrap,
      display: entry.display,
      btn: entry.btn,
      kind: entry.kind,
      commitIso: entry.commitIso,
      commitDisplayText: entry.commitDisplayText,
      viewYear,
      viewMonth,
      hour,
      minute,
    };
    entry.btn.setAttribute("aria-expanded", "true");
    pop.classList.remove("hidden");
    _renderSharedCalPop();
  }

  function enhanceLocaleDateInput(nativeEl) {
    if (!nativeEl || nativeEl.tagName !== "INPUT") return null;
    if (localeDateRegistry.has(nativeEl)) return localeDateRegistry.get(nativeEl);
    const kind = (nativeEl.getAttribute("type") || nativeEl.type || "").toLowerCase();
    if (kind !== "date" && kind !== "datetime-local" && kind !== "month") return null;
    if (!nativeEl.parentNode) return null;
    if (nativeEl.closest && nativeEl.closest("#uni-locale-cal-pop")) return null;

    const meta = _getLocaleDateMeta();
    const wrap = document.createElement("span");
    wrap.className = "uni-date-wrap";
    wrap.dataset.kind = kind;

    const hasInlineWidth = Boolean(nativeEl.style.width);
    const isSm = nativeEl.classList.contains("input-sm") || nativeEl.classList.contains("select-sm");
    const inCompactCtx = Boolean(
      hasInlineWidth ||
        isSm ||
        nativeEl.closest(".sent-date-lbl, .dream-date-field, .uni-date-lbl, .btn-row, .filter-bar") ||
        (nativeEl.parentElement &&
          nativeEl.parentElement.tagName === "LABEL" &&
          String(nativeEl.parentElement.getAttribute("style") || "").includes("inline-flex"))
    );

    if (inCompactCtx) wrap.classList.add("uni-date-inline");
    else wrap.classList.add("uni-date-block");
    if (isSm) wrap.classList.add("uni-date-sm");

    if (hasInlineWidth) {
      const pxMatch = String(nativeEl.style.width).match(/^(\d+(?:\.\d+)?)px$/);
      if (pxMatch) {
        const minPx = kind === "month" ? 164 : kind === "datetime-local" ? 186 : nativeEl.style.fontSize === "11px" ? 126 : 134;
        wrap.style.width = `${Math.max(Number(pxMatch[1]), minPx)}px`;
      } else {
        wrap.style.width = nativeEl.style.width;
      }
    }

    const display = document.createElement("input");
    display.type = "text";
    display.className = "uni-date-display";
    display.autocomplete = "off";
    display.spellcheck = false;
    display.inputMode = kind === "month" ? "text" : "numeric";
    display.placeholder =
      kind === "month" ? meta.monthPlaceholder : kind === "datetime-local" ? meta.dtPlaceholder : meta.datePlaceholder;
    if (nativeEl.title) {
      display.title = nativeEl.title;
      wrap.title = nativeEl.title;
    }
    if (nativeEl.style.fontSize) display.style.fontSize = nativeEl.style.fontSize;
    if (nativeEl.style.padding) display.style.padding = nativeEl.style.padding;

    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "uni-date-btn";
    btn.tabIndex = -1;
    btn.setAttribute("aria-label", kind === "month" ? "Wybierz miesiąc" : kind === "datetime-local" ? "Wybierz datę i godzinę" : "Wybierz datę");
    btn.setAttribute("aria-expanded", "false");
    btn.title = kind === "month" ? "Otwórz wybór miesiąca" : "Otwórz kalendarz";
    btn.innerHTML =
      '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="18" rx="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/></svg>';

    // Transfer required constraint to visible text input so native HTML5 validation focuses cleanly
    const wasRequired = nativeEl.hasAttribute("required");
    if (wasRequired) {
      nativeEl.removeAttribute("required");
      nativeEl.dataset.uniRequired = "1";
      display.required = true;
    }

    // Place visible display FIRST inside wrap so enclosing <label> focuses display, NOT offscreen native input
    nativeEl.parentNode.insertBefore(wrap, nativeEl);
    wrap.appendChild(display);
    wrap.appendChild(btn);
    wrap.appendChild(nativeEl);

    nativeEl.classList.add("uni-date-native");
    nativeEl.dataset.uniDateEnhanced = "1";
    nativeEl.tabIndex = -1;
    nativeEl.setAttribute("aria-hidden", "true");

    const syncAttrsFromNative = () => {
      const dis = !!nativeEl.disabled;
      display.disabled = dis;
      btn.disabled = dis;
      wrap.classList.toggle("is-disabled", dis);
      const hid = nativeEl.hidden || nativeEl.classList.contains("hidden");
      wrap.classList.toggle("hidden", hid);
      if (nativeEl.title && display.title !== nativeEl.title) {
        display.title = nativeEl.title;
        wrap.title = nativeEl.title;
      }
    };

    const syncDisplayFromNative = () => {
      const iso = nativeInputValDesc ? nativeInputValDesc.get.call(nativeEl) : nativeEl.value;
      const formatted = formatIsoToLocale(iso, kind);
      if (display.value !== formatted) display.value = formatted;
      display.setCustomValidity("");
      wrap.classList.remove("is-invalid");
    };

    const commitIso = (nextIso, fireEvents) => {
      const prevIso = nativeInputValDesc ? nativeInputValDesc.get.call(nativeEl) : nativeEl.value;
      if (nativeInputValDesc) nativeInputValDesc.set.call(nativeEl, nextIso);
      else nativeEl.value = nextIso;
      syncDisplayFromNative();
      if (fireEvents && nextIso !== prevIso) {
        nativeEl.dispatchEvent(new Event("input", { bubbles: true }));
        nativeEl.dispatchEvent(new Event("change", { bubbles: true }));
      }
    };

    // Intercept programmatic el.value = "..." assignments so visible locale text stays 100% synced
    if (nativeInputValDesc && nativeInputValDesc.configurable) {
      Object.defineProperty(nativeEl, "value", {
        configurable: true,
        enumerable: true,
        get() {
          return nativeInputValDesc.get.call(this);
        },
        set(val) {
          let str = val == null ? "" : String(val).trim();
          if (kind === "date" && str.length > 10 && /^\d{4}-\d{2}-\d{2}[T ]/.test(str)) {
            str = str.slice(0, 10);
          } else if (kind === "month" && str.length > 7 && /^\d{4}-\d{2}-/.test(str)) {
            str = str.slice(0, 7);
          }
          nativeInputValDesc.set.call(this, str);
          syncDisplayFromNative();
        },
      });
    }

    const commitDisplayText = (allowSilentRevert) => {
      const prevIso = nativeInputValDesc ? nativeInputValDesc.get.call(nativeEl) : nativeEl.value;
      const parsed = parseLocaleToIso(display.value, kind, prevIso);
      if (parsed.ok) {
        commitIso(parsed.iso, true);
        return true;
      }
      if (allowSilentRevert) {
        const expected = kind === "month" ? meta.monthPlaceholder : kind === "datetime-local" ? meta.dtPlaceholder : meta.datePlaceholder;
        display.setCustomValidity(`Nieprawidłowy format daty — użyj ${expected}`);
        wrap.classList.add("is-invalid");
      }
      return false;
    };

    const entry = { native: nativeEl, wrap, display, btn, kind, commitIso, commitDisplayText, syncDisplayFromNative };
    localeDateRegistry.set(nativeEl, entry);

    display.addEventListener("input", () => {
      display.setCustomValidity("");
      wrap.classList.remove("is-invalid");
      const prevIso = nativeInputValDesc ? nativeInputValDesc.get.call(nativeEl) : nativeEl.value;
      const rawTrim = display.value.trim();
      const isShortYearTyping = /[./-]\d{1,2}$/.test(rawTrim) && kind !== "month";
      const p = isShortYearTyping ? { ok: false, iso: "" } : parseLocaleToIso(rawTrim, kind, prevIso);
      if (p.ok && p.iso !== prevIso) {
        if (nativeInputValDesc) nativeInputValDesc.set.call(nativeEl, p.iso);
        else nativeEl.value = p.iso;
        nativeEl.dispatchEvent(new Event("change", { bubbles: true }));
      }
      nativeEl.dispatchEvent(new Event("input", { bubbles: true }));
      // If calendar is open and typed text already forms a valid date, live-sync calendar view
      if (sharedCalState && sharedCalState.native === nativeEl && sharedCalPop && !sharedCalPop.classList.contains("hidden")) {
        if (p.ok && p.iso) {
          const mm = p.iso.match(/^(\d{4})-(\d{2})/);
          if (mm) {
            sharedCalState.viewYear = Number(mm[1]);
            sharedCalState.viewMonth = Number(mm[2]) - 1;
            _renderSharedCalPop();
          }
        }
      }
    });

    display.addEventListener("blur", () => {
      // Do not prematurely validate while clicking inside the open calendar popover
      setTimeout(() => {
        if (sharedCalState && sharedCalState.native === nativeEl && sharedCalPop && !sharedCalPop.classList.contains("hidden")) {
          return;
        }
        commitDisplayText(true);
      }, 0);
    });

    display.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        const ok = commitDisplayText(true);
        if (sharedCalState && sharedCalState.native === nativeEl) {
          _closeSharedCalPop(false);
        }
        if (ok) {
          nativeEl.dispatchEvent(new CustomEvent("uni:dateenter", { bubbles: true }));
        } else {
          e.preventDefault();
          display.reportValidity();
        }
      } else if (e.key === "ArrowDown" && (!sharedCalPop || sharedCalPop.classList.contains("hidden"))) {
        e.preventDefault();
        _openSharedCalPop(entry);
      }
    });

    display.addEventListener("click", () => {
      if (!sharedCalState || sharedCalState.native !== nativeEl || !sharedCalPop || sharedCalPop.classList.contains("hidden")) {
        _openSharedCalPop(entry);
      }
    });

    btn.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      if (sharedCalState && sharedCalState.native === nativeEl && sharedCalPop && !sharedCalPop.classList.contains("hidden")) {
        _closeSharedCalPop(true);
      } else {
        _openSharedCalPop(entry);
      }
    });

    nativeEl.addEventListener("focus", () => {
      if (document.contains(display)) display.focus();
    });

    if (nativeEl.form) {
      nativeEl.form.addEventListener("reset", () => setTimeout(syncDisplayFromNative, 0));
    }

    const attrObs = new MutationObserver(() => syncAttrsFromNative());
    attrObs.observe(nativeEl, { attributes: true, attributeFilter: ["disabled", "hidden", "class", "title"] });

    syncAttrsFromNative();
    syncDisplayFromNative();
    return entry;
  }

  function initLocaleDateInputs(rootEl) {
    const scope = rootEl || document;
    if (scope.querySelectorAll) {
      scope.querySelectorAll(LOCALE_DATE_SELECTOR).forEach((el) => {
        enhanceLocaleDateInput(el);
      });
    }
    if (!localeDateObserverStarted && document.body && typeof MutationObserver === "function") {
      localeDateObserverStarted = true;
      const domObs = new MutationObserver((mutations) => {
        for (const m of mutations) {
          for (const node of m.addedNodes) {
            if (!node || node.nodeType !== 1) continue;
            if (node.id === "uni-locale-cal-pop" || (node.classList && node.classList.contains("uni-date-wrap"))) continue;
            if (node.matches && node.matches(LOCALE_DATE_SELECTOR)) {
              enhanceLocaleDateInput(node);
            } else if (node.querySelectorAll) {
              const found = node.querySelectorAll(LOCALE_DATE_SELECTOR);
              if (found.length) {
                found.forEach((inp) => enhanceLocaleDateInput(inp));
              }
            }
          }
        }
      });
      domObs.observe(document.body, { childList: true, subtree: true });
    }
  }

  window.AlfredListKit = {
    DATE_PRESETS,
    FUTURE_DATE_PRESETS,
    getAppLocale,
    formatIsoToLocale,
    parseLocaleToIso,
    enhanceLocaleDateInput,
    initLocaleDateInputs,
    isoDateOffset,
    presetToDateBounds,
    parseAnyDateMs,
    matchesDateFilter,
    runBatch,
    wireShiftSelect,
    observeLoadMore,
    splitMultiFilter,
    matchesMultiFilter,
    enhanceMultiFilter,
    restoreSelectValue,
    syncMultiFilter,
    syncAllMultiFilters,
    initAllMultiFilters,
    setLoading,
    withLoading,
    wireExplicitSearchBar,
    extractSortKey,
    attachTableSorting,
    initAllTableSorting,
    attachServerDatePresets,
    enhanceList,
    getEnhanced: (id) => enhancedRegistry.get(id) || null,
    listEnhancedIds: () => Array.from(enhancedRegistry.keys()),
    initAllAdminLists,
  };

  const scheduleInitLists = () => {
    // Enhance all date/datetime/month pickers synchronously so native US masks never flash
    initLocaleDateInputs();
    if (typeof window.requestIdleCallback === "function") {
      window.requestIdleCallback(() => initAllAdminLists(), { timeout: 600 });
    } else {
      setTimeout(initAllAdminLists, 30);
    }
  };
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", scheduleInitLists);
  } else {
    scheduleInitLists();
  }
})();
