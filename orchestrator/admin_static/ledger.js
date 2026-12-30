/**
 * Alfred Dedicated Shopping List & Expenses (Single + Recurring) Admin UI Module.
 *
 * Exposes `window.AlfredLedger`:
 *   - loadShoppingTab()
 *   - loadExpensesTab(subtab)
 */
(function () {
  "use strict";

  const $ = (sel) => document.querySelector(sel);
  const esc = (s) =>
    typeof window.esc === "function"
      ? window.esc(s)
      : String(s ?? "")
          .replace(/&/g, "&amp;")
          .replace(/</g, "&lt;")
          .replace(/>/g, "&gt;")
          .replace(/"/g, "&quot;")
          .replace(/'/g, "&#39;");
  const apiJson = (url, opts) => window.apiJson(url, opts);
  const showToast = (msg, isErr) => (typeof window.showToast === "function" ? window.showToast(msg, !!isErr) : null);
  const fmtTime = (iso) => (typeof window.fmtTime === "function" ? window.fmtTime(iso) : String(iso || "—"));
  const fmtDateOnly = (val) => (typeof window.fmtDateOnly === "function" ? window.fmtDateOnly(val) : String(val || "—"));
  const fmtMonthOnly = (val) => (typeof window.fmtMonthOnly === "function" ? window.fmtMonthOnly(val) : String(val || "—"));
  const _fmtPeriodLabel = (val) => {
    const s = String(val || "").trim();
    return /^\d{4}-\d{2}$/.test(s) ? fmtMonthOnly(s) : s;
  };
  const _fmtMonthAxis = (ym, yearOnly) => {
    const m = String(ym || "").match(/^(\d{4})-(\d{2})$/);
    if (!m) return String(ym || "");
    const loc = typeof window.getAppLocale === "function" ? window.getAppLocale() : "pl-PL";
    try {
      const d = new Date(Number(m[1]), Number(m[2]) - 1, 1, 12, 0, 0);
      const mon = new Intl.DateTimeFormat(loc, { month: "short" }).format(d).replace(/\.$/, "");
      return yearOnly ? mon : `${mon} ${m[1].slice(2)}`;
    } catch {
      return yearOnly ? m[2] : `${m[2]}.${m[1].slice(2)}`;
    }
  };
  const scopePillHtml = (sc, fl) =>
    typeof window.scopePillHtml === "function" ? window.scopePillHtml(sc, fl) : `<span class="pill pill-ok">${esc(sc)}</span>`;

  const CADENCE_LABELS = {
    once: "1× Jednorazowa",
    daily: "Codziennie",
    weekly: "Co tydzień",
    monthly: "Co miesiąc",
    quarterly: "Co kwartał",
    yearly: "Co rok",
  };

  const BEN_LABELS = {
    wspolne: "👥 Wspólne",
    dom: "🏠 Dom",
    romek: "🧒 Romek",
    przemek: "👤 Przemek",
    marta: "👤 Marta",
  };

  const PAYER_LABELS = {
    przemek: "Przemek",
    marta: "Marta",
  };

  const SOURCE_LABELS = {
    eparagon_lidl: "🟡 Lidl Plus (e-paragon)",
    eparagon_biedronka: "🐞 Biedronka (e-paragon)",
    eparagon_rossmann: "💄 Rossmann PL (e-paragon)",
    eparagon_myorlen: "🔥 myORLEN (gaz)",
    eparagon_tauron: "⚡ Mój TAURON (prąd)",
    receipt: "🧾 Paragon",
    invoice: "📄 Faktura",
    payment_confirmation: "🏦 Potw. płatności",
    bill: "💡 Opłata / rachunek",
    bill_onetime: "1️⃣ Opłata jednorazowa",
    vehicle: "🚗 Pojazd",
    manual: "✍️ Ręczny",
    recurring: "🔁 Opłata cykliczna",
    voice: "🎤 Głos",
    signal: "💬 Signal",
    shopping: "🛒 Zakupy",
  };

  const DOC_TYPE_LABELS = {
    receipt: "🧾 Paragon",
    ereceipt: "🏪 E-paragon",
    invoice: "📄 Faktura",
    payment_confirmation: "🏦 Potw. płatności",
    bill: "💡 Rachunek",
    policy: "🛡️ Polisa",
    manual: "✍️ Ręczny",
    other: "📎 Dokument",
  };

  const SECTION_LABELS = {
    purchases: "🛒 Zakupy i wydatki",
    bills: "🧾 Opłaty",
    vehicles: "🚗 Pojazdy",
  };

  const VEH_TYPE_ICONS = {
    car: "🚗",
    motorcycle: "🏍️",
    other: "🚐",
  };

  const VEH_EXP_LABELS = {
    fuel: "⛽ Paliwo / ładowanie",
    service: "🔧 Serwis i naprawy",
    insurance: "🛡️ Ubezpieczenie (OC/AC)",
    inspection: "📋 Przegląd techniczny",
    tires: "🛞 Opony i wulkanizacja",
    parts: "⚙️ Części i akcesoria",
    wash: "🧼 Myjnia i kosmetyka",
    tolls: "🛣️ Autostrady i parking",
    tax_fees: "🏛️ Podatki i rejestracja",
    other: "🚗 Inne",
  };

  function fmtPln(val, cur = "PLN") {
    if (val === null || val === undefined || val === "") return "〰️ Kwota zmienna";
    const n = Number(val || 0);
    const s = n.toLocaleString("pl-PL", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    return (cur || "PLN").toUpperCase() === "PLN" ? `${s} zł` : `${s} ${cur}`;
  }

  function payerLbl(p) {
    const k = String(p || "przemek").toLowerCase();
    const hhName = window.AlfredHousehold?.displayName?.(k);
    if (hhName) return hhName;
    return PAYER_LABELS[k] || (k.charAt(0).toUpperCase() + k.slice(1));
  }

  function _getHouseholdAdults() {
    const hhAdults = window.AlfredHousehold?.adults?.();
    if (Array.isArray(hhAdults) && hhAdults.length >= 2) {
      return hhAdults.map((m) => ({ id: String(m.id).toLowerCase(), display_name: m.display_name || payerLbl(m.id) }));
    }
    const sel = $("#exp-add-payer");
    if (sel && sel.options && sel.options.length >= 2) {
      const out = [];
      for (const opt of sel.options) {
        if (opt.value && !["all", "split"].includes(opt.value)) {
          out.push({ id: String(opt.value).toLowerCase(), display_name: payerLbl(opt.value) });
        }
      }
      if (out.length >= 2) return out;
    }
    return [
      { id: "przemek", display_name: payerLbl("przemek") },
      { id: "marta", display_name: payerLbl("marta") },
    ];
  }

  function _parsePlNum(raw) {
    if (raw === null || raw === undefined) return null;
    const s = String(raw)
      .replace(/(?:pln|zł|zl|eur|usd|gbp|chf|€|\$|%)/gi, "")
      .replace(/[\u00a0\s]+/g, "")
      .trim();
    if (!s) return null;
    let norm = s;
    if (norm.includes(",") && norm.includes(".")) {
      norm = norm.lastIndexOf(",") > norm.lastIndexOf(".") ? norm.replace(/\./g, "").replace(",", ".") : norm.replace(/,/g, "");
    } else if (norm.includes(",")) {
      norm = norm.replace(",", ".");
    }
    const n = Number(norm);
    return Number.isFinite(n) && n >= 0 ? n : null;
  }

  function _round2(n) {
    return Math.round((Number(n || 0) + Number.EPSILON) * 100) / 100;
  }

  function _fmtSplitNum(n, alwaysDecimals = false) {
    const v = _round2(n);
    if (!alwaysDecimals && Math.abs(v - Math.round(v)) < 0.005) return String(Math.round(v));
    return v.toFixed(alwaysDecimals ? 2 : (Math.abs(v * 10 - Math.round(v * 10)) < 0.05 ? 1 : 2)).replace(".", ",");
  }

  function _fmtPctShort(p) {
    const v = _round2(p);
    return Math.abs(v - Math.round(v)) < 0.05 ? `${Math.round(v)}%` : `${v.toFixed(1).replace(".", ",")}%`;
  }

  function _currencyUnit(cur) {
    const c = String(cur || "PLN").toUpperCase();
    return c === "PLN" ? "zł" : c;
  }

  function _expensePayerShares(ex) {
    const amt = Number(ex?.amount || 0);
    const splits = Array.isArray(ex?.payer_splits) ? ex.payer_splits : [];
    if (splits.length >= 2 && amt > 0) {
      const shares = [];
      let sum = 0;
      for (const s of splits) {
        const pid = String(s?.payer || "").toLowerCase();
        if (!pid) continue;
        const val = s.amount != null ? Number(s.amount) : (s.pct != null ? _round2((amt * Number(s.pct)) / 100) : 0);
        if (val > 0) {
          shares.push({ payer: pid, amount: val });
          sum += val;
        }
      }
      if (shares.length >= 2 && sum > 0) {
        const diff = _round2(amt - sum);
        if (Math.abs(diff) >= 0.01 && Math.abs(diff) <= 0.05) {
          shares[0].amount = _round2(shares[0].amount + diff);
        }
        return shares;
      }
    }
    return [{ payer: String(ex?.paid_by || "przemek").toLowerCase(), amount: amt }];
  }

  function _payerSearchTokens(item) {
    const parts = [payerLbl(item?.paid_by), String(item?.paid_by || "")];
    if (Array.isArray(item?.payer_splits) && item.payer_splits.length >= 2) {
      parts.push("podział", "split");
      for (const s of item.payer_splits) {
        parts.push(payerLbl(s.payer), String(s.payer || ""));
      }
    }
    return parts.join(" ");
  }

  function payerBadgeHtml(item) {
    const splits = Array.isArray(item?.payer_splits) ? item.payer_splits : [];
    if (splits.length >= 2) {
      const cur = item.currency || "PLN";
      const mode = String(splits[0]?.mode || "percent").toLowerCase();
      const shortParts = splits.map((s) => {
        const nm = payerLbl(s.payer);
        if (mode === "amount" && s.amount != null) return `${nm} ${fmtPln(s.amount, cur)}`;
        return `${nm} ${_fmtPctShort(s.pct)}`;
      });
      const tipParts = splits.map((s) => {
        const nm = payerLbl(s.payer);
        const pStr = s.pct != null ? _fmtPctShort(s.pct) : "";
        const aStr = s.amount != null ? fmtPln(s.amount, cur) : "";
        return aStr && pStr ? `${nm}: ${pStr} (${aStr})` : (aStr || `${nm}: ${pStr}`);
      });
      return `<span class="pill pill-split-payer" title="Podział płatności — ${esc(tipParts.join(" + "))}">👥 ${esc(shortParts.join(" · "))}</span>`;
    }
    return `<span class="pill pill-blue" title="Płatnik (kto zapłacił)">👤 ${esc(payerLbl(item?.paid_by))}</span>`;
  }

  function payerDetailText(item) {
    const splits = Array.isArray(item?.payer_splits) ? item.payer_splits : [];
    if (splits.length >= 2) {
      const cur = item.currency || "PLN";
      return splits
        .map((s) => {
          const nm = payerLbl(s.payer);
          const pStr = s.pct != null ? _fmtPctShort(s.pct) : "";
          const aStr = s.amount != null ? fmtPln(s.amount, cur) : "";
          return aStr && pStr ? `${nm} ${pStr} (${aStr})` : (aStr || `${nm} ${pStr}`);
        })
        .join(" + ");
    }
    return payerLbl(item?.paid_by);
  }

  // Reusable Interactive Split-Payer Widget Controller (mounted across all 5 expense/bill forms)
  const payerSplitControllers = {};

  function createPayerSplitController(cfg) {
    const adultsInit = _getHouseholdAdults();
    const st = {
      enabled: false,
      mode: "percent",
      p1: adultsInit[0]?.id || "przemek",
      p2: adultsInit[1]?.id || "marta",
      pct1: 50,
      pct2: 50,
      amt1: "",
      amt2: "",
      currencyOverride: null,
      mounted: false,
    };

    const getSel = () => $(cfg.payerSelectSel);
    const getBtn = () => $(cfg.toggleBtnSel);
    const getPanel = () => $(cfg.panelSel);
    const getAmtEl = () => (cfg.amountInputSel ? $(cfg.amountInputSel) : null);
    const getCurEl = () => (cfg.currencySelectSel ? $(cfg.currencySelectSel) : null);
    const getVarEl = () => (cfg.variableCheckboxSel ? $(cfg.variableCheckboxSel) : null);

    const isVariable = () => Boolean(getVarEl()?.checked);
    const getCurrency = () => (getCurEl()?.value || st.currencyOverride || "PLN").toUpperCase();
    const getTotalAmount = () => {
      if (isVariable()) return null;
      const v = _parsePlNum(getAmtEl()?.value);
      return v !== null && v > 0 ? _round2(v) : null;
    };

    let els = null;

    function populateResidentSelects() {
      if (!els) return;
      const adults = _getHouseholdAdults();
      if (!adults.some((a) => a.id === st.p1) && adults[0]) st.p1 = adults[0].id;
      if ((!adults.some((a) => a.id === st.p2) || st.p2 === st.p1) && adults.length >= 2) {
        st.p2 = (adults.find((a) => a.id !== st.p1) || adults[1]).id;
      }
      const optsHtml = adults.map((a) => `<option value="${esc(a.id)}">${esc(a.display_name)}</option>`).join("");
      els.selA.innerHTML = optsHtml;
      els.selB.innerHTML = optsHtml;
      els.selA.value = st.p1;
      els.selB.value = st.p2;
    }

    function ensureMounted() {
      const panel = getPanel();
      if (!panel || st.mounted) return;
      const pfx = cfg.idPrefix;
      panel.innerHTML = `
        <div class="payer-split-head">
          <div class="payer-split-title-wrap">
            <span class="payer-split-title">👥 Podział płatności (2 płatników)</span>
            <span class="payer-split-total-pill" data-ps="total-pill"></span>
          </div>
          <div class="payer-split-head-right">
            <div class="payer-split-seg" role="group" aria-label="Tryb podziału">
              <button type="button" class="payer-split-seg-btn active" data-ps-mode="percent">% Procentowo</button>
              <button type="button" class="payer-split-seg-btn" data-ps-mode="amount">zł Kwotowo</button>
            </div>
            <button type="button" class="payer-split-close-btn" data-ps="close" title="Wróć do jednego płatnika">✕ 1 płatnik</button>
          </div>
        </div>
        <div class="payer-split-presets">
          <span class="payer-split-preset-lbl">Szybki podział:</span>
          <button type="button" class="payer-split-preset-btn" data-ps-preset="50">50 / 50</button>
          <button type="button" class="payer-split-preset-btn" data-ps-preset="60">60 / 40</button>
          <button type="button" class="payer-split-preset-btn" data-ps-preset="70">70 / 30</button>
          <button type="button" class="payer-split-preset-btn" data-ps-preset="80">80 / 20</button>
          <button type="button" class="payer-split-swap-btn" data-ps="swap" title="Zamień proporcje między płatnikami">⇄ Zamień</button>
        </div>
        <div class="payer-split-bar-wrap">
          <div class="payer-split-bar" aria-hidden="true">
            <div class="payer-split-seg-a" data-ps="bar-a" style="width:50%"></div>
            <div class="payer-split-seg-b" data-ps="bar-b" style="width:50%"></div>
          </div>
          <input type="range" class="payer-split-range" data-ps="slider" min="0" max="100" step="1" value="50" aria-label="Proporcja podziału płatności" />
        </div>
        <div class="payer-split-cards">
          <div class="payer-split-card payer-split-card-a">
            <div class="payer-split-card-top">
              <span class="payer-split-dot payer-split-dot-a"></span>
              <select class="payer-split-resident-sel" id="${pfx}-ps-res-a" data-ps="res-a" aria-label="Pierwszy płatnik"></select>
            </div>
            <div class="payer-split-input-wrap">
              <input type="text" inputmode="decimal" class="payer-split-input" id="${pfx}-ps-val-a" data-ps="val-a" placeholder="50" />
              <span class="payer-split-unit" data-ps="unit-a">%</span>
            </div>
            <div class="payer-split-mirror" data-ps="mirror-a"></div>
          </div>
          <div class="payer-split-card payer-split-card-b">
            <div class="payer-split-card-top">
              <span class="payer-split-dot payer-split-dot-b"></span>
              <select class="payer-split-resident-sel" id="${pfx}-ps-res-b" data-ps="res-b" aria-label="Drugi płatnik"></select>
            </div>
            <div class="payer-split-input-wrap">
              <input type="text" inputmode="decimal" class="payer-split-input" id="${pfx}-ps-val-b" data-ps="val-b" placeholder="50" />
              <span class="payer-split-unit" data-ps="unit-b">%</span>
            </div>
            <div class="payer-split-mirror" data-ps="mirror-b"></div>
          </div>
        </div>
        <div class="payer-split-status ok" data-ps="status"></div>
      `;
      els = {
        panel,
        totalPill: panel.querySelector('[data-ps="total-pill"]'),
        modePctBtn: panel.querySelector('[data-ps-mode="percent"]'),
        modeAmtBtn: panel.querySelector('[data-ps-mode="amount"]'),
        closeBtn: panel.querySelector('[data-ps="close"]'),
        presetBtns: Array.from(panel.querySelectorAll("[data-ps-preset]")),
        swapBtn: panel.querySelector('[data-ps="swap"]'),
        barA: panel.querySelector('[data-ps="bar-a"]'),
        barB: panel.querySelector('[data-ps="bar-b"]'),
        slider: panel.querySelector('[data-ps="slider"]'),
        selA: panel.querySelector('[data-ps="res-a"]'),
        selB: panel.querySelector('[data-ps="res-b"]'),
        valA: panel.querySelector('[data-ps="val-a"]'),
        valB: panel.querySelector('[data-ps="val-b"]'),
        unitA: panel.querySelector('[data-ps="unit-a"]'),
        unitB: panel.querySelector('[data-ps="unit-b"]'),
        mirrorA: panel.querySelector('[data-ps="mirror-a"]'),
        mirrorB: panel.querySelector('[data-ps="mirror-b"]'),
        status: panel.querySelector('[data-ps="status"]'),
      };
      populateResidentSelects();

      els.closeBtn.addEventListener("click", () => setEnabled(false));
      els.modePctBtn.addEventListener("click", () => setMode("percent"));
      els.modeAmtBtn.addEventListener("click", () => setMode("amount"));

      els.presetBtns.forEach((btn) => {
        btn.addEventListener("click", () => {
          const p = Number(btn.getAttribute("data-ps-preset") || 50);
          applyPercentPair(p, 100 - p);
        });
      });

      els.swapBtn.addEventListener("click", () => {
        const prevP1 = st.pct1;
        st.pct1 = st.pct2;
        st.pct2 = prevP1;
        const prevA1 = st.amt1;
        st.amt1 = st.amt2;
        st.amt2 = prevA1;
        refreshView();
      });

      els.selA.addEventListener("change", () => {
        const nextA = els.selA.value;
        if (nextA === st.p2) st.p2 = st.p1;
        st.p1 = nextA;
        els.selB.value = st.p2;
        refreshView();
      });
      els.selB.addEventListener("change", () => {
        const nextB = els.selB.value;
        if (nextB === st.p1) st.p1 = st.p2;
        st.p2 = nextB;
        els.selA.value = st.p1;
        refreshView();
      });

      els.slider.addEventListener("input", () => {
        const p1 = Math.max(0, Math.min(100, Number(els.slider.value || 50)));
        applyPercentPair(p1, 100 - p1);
      });

      els.valA.addEventListener("input", () => onShareInput("a"));
      els.valB.addEventListener("input", () => onShareInput("b"));

      els.status.addEventListener("click", (ev) => {
        const actBtn = ev.target.closest("[data-ps-fix]");
        if (!actBtn) return;
        const act = actBtn.getAttribute("data-ps-fix");
        const tot = getTotalAmount();
        if (act === "scale" && tot !== null) {
          const a1 = _round2((tot * st.pct1) / 100);
          const a2 = _round2(tot - a1);
          st.amt1 = _fmtSplitNum(a1, true);
          st.amt2 = _fmtSplitNum(a2, true);
          refreshView();
        } else if (act === "bal-b" && tot !== null) {
          const a1 = _parsePlNum(st.amt1) ?? 0;
          const clamped1 = Math.min(tot, Math.max(0, _round2(a1)));
          const a2 = _round2(tot - clamped1);
          st.amt1 = _fmtSplitNum(clamped1, true);
          st.amt2 = _fmtSplitNum(a2, true);
          st.pct1 = tot > 0 ? _round2((clamped1 / tot) * 100) : 50;
          st.pct2 = _round2(100 - st.pct1);
          refreshView();
        } else if (act === "set-total") {
          const a1 = _parsePlNum(st.amt1) ?? 0;
          const a2 = _parsePlNum(st.amt2) ?? 0;
          const sum = _round2(a1 + a2);
          const amtEl = getAmtEl();
          if (amtEl && sum > 0) {
            amtEl.value = _fmtSplitNum(sum, true);
            amtEl.dispatchEvent(new Event("input", { bubbles: true }));
          }
          refreshView();
        }
      });

      st.mounted = true;
    }

    function applyPercentPair(p1, p2) {
      st.pct1 = _round2(Math.max(0, Math.min(100, p1)));
      st.pct2 = _round2(100 - st.pct1);
      const tot = getTotalAmount();
      if (st.mode === "amount" && tot !== null) {
        const a1 = _round2((tot * st.pct1) / 100);
        const a2 = _round2(tot - a1);
        st.amt1 = _fmtSplitNum(a1, true);
        st.amt2 = _fmtSplitNum(a2, true);
      }
      refreshView();
    }

    function onShareInput(which) {
      if (!els) return;
      if (st.mode === "percent") {
        const raw = which === "a" ? els.valA.value : els.valB.value;
        const n = _parsePlNum(raw);
        if (n === null) {
          refreshView({ skipInput: which });
          return;
        }
        const clamped = _round2(Math.max(0, Math.min(100, n)));
        if (which === "a") {
          st.pct1 = clamped;
          st.pct2 = _round2(100 - clamped);
        } else {
          st.pct2 = clamped;
          st.pct1 = _round2(100 - clamped);
        }
        refreshView({ skipInput: which });
      } else {
        const rawA = els.valA.value;
        const rawB = els.valB.value;
        if (which === "a") st.amt1 = rawA;
        else st.amt2 = rawB;
        const tot = getTotalAmount();
        const nCur = _parsePlNum(which === "a" ? rawA : rawB);
        if (tot !== null && nCur !== null) {
          const other = _round2(Math.max(0, tot - nCur));
          if (which === "a") {
            st.amt2 = _fmtSplitNum(other, true);
          } else {
            st.amt1 = _fmtSplitNum(other, true);
          }
        }
        const a1 = _parsePlNum(st.amt1) ?? 0;
        const a2 = _parsePlNum(st.amt2) ?? 0;
        const base = tot !== null && Math.abs(a1 + a2 - tot) <= 0.02 ? tot : (a1 + a2);
        if (base > 0) {
          st.pct1 = _round2(Math.min(100, (a1 / base) * 100));
          st.pct2 = _round2(100 - st.pct1);
        }
        refreshView({ skipInput: which });
      }
    }

    function setMode(nextMode) {
      if (nextMode === "amount" && isVariable()) {
        showToast("Dla opłaty o zmiennej kwocie użyj podziału procentowego (%).", true);
        return;
      }
      if (st.mode === nextMode) return;
      const tot = getTotalAmount();
      if (nextMode === "amount") {
        st.mode = "amount";
        if (tot !== null) {
          const a1 = _round2((tot * st.pct1) / 100);
          const a2 = _round2(tot - a1);
          st.amt1 = _fmtSplitNum(a1, true);
          st.amt2 = _fmtSplitNum(a2, true);
        } else if (!st.amt1 && !st.amt2) {
          st.amt1 = "";
          st.amt2 = "";
        }
      } else {
        const a1 = _parsePlNum(st.amt1) ?? 0;
        const a2 = _parsePlNum(st.amt2) ?? 0;
        if (a1 + a2 > 0) {
          st.pct1 = _round2((a1 / (a1 + a2)) * 100);
          st.pct2 = _round2(100 - st.pct1);
        }
        st.mode = "percent";
      }
      refreshView();
    }

    function updateToggleButton() {
      const btn = getBtn();
      const sel = getSel();
      if (sel) {
        sel.classList.toggle("is-split-dimmed", st.enabled);
        sel.title = st.enabled ? "Aktywny podział na 2 płatników (poniżej)" : "Płatnik (domownik)";
      }
      if (!btn) return;
      btn.classList.toggle("active", st.enabled);
      if (!st.enabled) {
        btn.textContent = "👥 Podziel";
        return;
      }
      const curUnit = _currencyUnit(getCurrency());
      if (st.mode === "amount") {
        const a1 = _parsePlNum(st.amt1);
        const a2 = _parsePlNum(st.amt2);
        if (a1 !== null && a2 !== null && (a1 > 0 || a2 > 0)) {
          btn.textContent = `👥 ${_fmtSplitNum(a1)} / ${_fmtSplitNum(a2)} ${curUnit}`;
          return;
        }
      }
      btn.textContent = `👥 ${_fmtPctShort(st.pct1)} / ${_fmtPctShort(st.pct2)}`;
    }

    function refreshView(opts = {}) {
      const panel = getPanel();
      if (!panel) return;
      if (!st.enabled) {
        panel.classList.add("hidden");
        updateToggleButton();
        return;
      }
      ensureMounted();
      panel.classList.remove("hidden");

      const varMode = isVariable();
      if (varMode && st.mode === "amount") {
        st.mode = "percent";
      }

      const cur = getCurrency();
      const unitLbl = _currencyUnit(cur);
      const tot = getTotalAmount();

      els.modePctBtn.classList.toggle("active", st.mode === "percent");
      els.modeAmtBtn.classList.toggle("active", st.mode === "amount");
      els.modeAmtBtn.textContent = `${unitLbl} Kwotowo`;
      els.modeAmtBtn.disabled = varMode;
      els.modeAmtBtn.title = varMode ? "Dla opłaty zmiennej dostępny jest podział procentowy (%)" : `Podaj dokładne kwoty w ${unitLbl}`;

      if (varMode) {
        els.totalPill.textContent = "〰️ Kwota zmienna — podział %";
      } else if (tot !== null) {
        els.totalPill.textContent = `Kwota: ${fmtPln(tot, cur)}`;
      } else {
        els.totalPill.textContent = st.mode === "amount" ? "Wpisz kwoty płatników" : "Podaj kwotę wydatku";
      }

      els.unitA.textContent = st.mode === "percent" ? "%" : unitLbl;
      els.unitB.textContent = st.mode === "percent" ? "%" : unitLbl;

      if (st.mode === "percent") {
        if (opts.skipInput !== "a") els.valA.value = _fmtSplitNum(st.pct1);
        if (opts.skipInput !== "b") els.valB.value = _fmtSplitNum(st.pct2);
      } else {
        if (opts.skipInput !== "a") els.valA.value = st.amt1;
        if (opts.skipInput !== "b") els.valB.value = st.amt2;
      }

      // Compute display percentages & amounts for bar, mirrors, status
      let dispPct1 = st.pct1;
      let dispPct2 = st.pct2;
      let dispAmt1 = tot !== null ? _round2((tot * st.pct1) / 100) : null;
      let dispAmt2 = tot !== null ? _round2(tot - (dispAmt1 ?? 0)) : null;

      if (st.mode === "amount") {
        const a1 = _parsePlNum(st.amt1);
        const a2 = _parsePlNum(st.amt2);
        dispAmt1 = a1;
        dispAmt2 = a2;
        const sumA = _round2((a1 ?? 0) + (a2 ?? 0));
        if (sumA > 0) {
          dispPct1 = _round2(((a1 ?? 0) / sumA) * 100);
          dispPct2 = _round2(100 - dispPct1);
        }
      }

      const nameA = payerLbl(st.p1);
      const nameB = payerLbl(st.p2);
      els.barA.style.width = `${Math.max(0, Math.min(100, dispPct1))}%`;
      els.barB.style.width = `${Math.max(0, Math.min(100, dispPct2))}%`;
      els.barA.textContent = dispPct1 >= 18 ? `${nameA} ${_fmtPctShort(dispPct1)}` : (dispPct1 >= 9 ? _fmtPctShort(dispPct1) : "");
      els.barB.textContent = dispPct2 >= 18 ? `${nameB} ${_fmtPctShort(dispPct2)}` : (dispPct2 >= 9 ? _fmtPctShort(dispPct2) : "");
      els.slider.value = String(Math.round(Math.max(0, Math.min(100, dispPct1))));

      els.presetBtns.forEach((btn) => {
        const pv = Number(btn.getAttribute("data-ps-preset") || 0);
        btn.classList.toggle("active", Math.abs(dispPct1 - pv) < 0.25);
      });

      if (st.mode === "percent") {
        if (varMode) {
          els.mirrorA.innerHTML = `Wyliczane z faktury przy księgowaniu`;
          els.mirrorB.innerHTML = `Wyliczane z faktury przy księgowaniu`;
        } else if (tot !== null) {
          els.mirrorA.innerHTML = `= <strong>${esc(fmtPln(dispAmt1, cur))}</strong>`;
          els.mirrorB.innerHTML = `= <strong>${esc(fmtPln(dispAmt2, cur))}</strong>`;
        } else {
          els.mirrorA.innerHTML = `Udział: <strong>${esc(_fmtPctShort(dispPct1))}</strong>`;
          els.mirrorB.innerHTML = `Udział: <strong>${esc(_fmtPctShort(dispPct2))}</strong>`;
        }
      } else {
        els.mirrorA.innerHTML = dispAmt1 !== null ? `= <strong>${esc(_fmtPctShort(dispPct1))}</strong> udziału` : `Podaj kwotę (${esc(unitLbl)})`;
        els.mirrorB.innerHTML = dispAmt2 !== null ? `= <strong>${esc(_fmtPctShort(dispPct2))}</strong> udziału` : `Podaj kwotę (${esc(unitLbl)})`;
      }

      // Status strip + 1-click balance helpers
      if (st.mode === "percent") {
        const pctSum = _round2(st.pct1 + st.pct2);
        if (Math.abs(pctSum - 100) > 0.5) {
          els.status.className = "payer-split-status warn";
          els.status.innerHTML = `<span>⚠️ Suma udziałów wynosi <strong>${esc(_fmtPctShort(pctSum))}</strong> (wymagane 100%).</span>`;
        } else if (varMode) {
          els.status.className = "payer-split-status info";
          els.status.innerHTML = `<span>💡 Zapisany podział <strong>${esc(nameA)} ${_fmtPctShort(st.pct1)} / ${esc(nameB)} ${_fmtPctShort(st.pct2)}</strong> — przy księgowaniu rachunku kwoty przeliczą się automatycznie.</span>`;
        } else if (tot !== null) {
          els.status.className = "payer-split-status ok";
          els.status.innerHTML = `<span>✅ ${esc(nameA)}: <strong>${esc(fmtPln(dispAmt1, cur))}</strong> (${esc(_fmtPctShort(st.pct1))}) + ${esc(nameB)}: <strong>${esc(fmtPln(dispAmt2, cur))}</strong> (${esc(_fmtPctShort(st.pct2))}) = <strong>${esc(fmtPln(tot, cur))}</strong></span>`;
        } else {
          els.status.className = "payer-split-status info";
          els.status.innerHTML = `<span>ℹ️ Proporcja <strong>${esc(nameA)} ${_fmtPctShort(st.pct1)} / ${esc(nameB)} ${_fmtPctShort(st.pct2)}</strong> — wpisz kwotę powyżej, aby zobaczyć dokładny podział w ${esc(unitLbl)}.</span>`;
        }
      } else {
        const a1 = _parsePlNum(st.amt1) ?? 0;
        const a2 = _parsePlNum(st.amt2) ?? 0;
        const sumA = _round2(a1 + a2);
        if (tot === null) {
          if (sumA > 0) {
            els.status.className = "payer-split-status info";
            els.status.innerHTML = `<span>💡 Suma podziału: <strong>${esc(fmtPln(sumA, cur))}</strong> (${esc(_fmtPctShort(dispPct1))} / ${esc(_fmtPctShort(dispPct2))})</span>
              <span class="payer-split-status-actions"><button type="button" class="btn btn-primary btn-xs" data-ps-fix="set-total">✨ Ustaw kwotę: ${esc(fmtPln(sumA, cur))}</button></span>`;
          } else {
            els.status.className = "payer-split-status info";
            els.status.innerHTML = `<span>ℹ️ Wpisz kwoty dla ${esc(nameA)} i ${esc(nameB)} albo podaj łączną kwotę wydatku powyżej.</span>`;
          }
        } else {
          const diff = _round2(tot - sumA);
          if (Math.abs(diff) <= 0.02) {
            els.status.className = "payer-split-status ok";
            els.status.innerHTML = `<span>✅ Suma zgodna: <strong>${esc(fmtPln(sumA, cur))}</strong> (${esc(nameA)} ${esc(_fmtPctShort(dispPct1))} · ${esc(nameB)} ${esc(_fmtPctShort(dispPct2))})</span>`;
          } else {
            const diffLbl = diff > 0 ? `brakuje ${fmtPln(diff, cur)}` : `nadwyżka ${fmtPln(Math.abs(diff), cur)}`;
            els.status.className = "payer-split-status warn";
            els.status.innerHTML = `<span>⚠️ Suma: <strong>${esc(fmtPln(sumA, cur))}</strong> ≠ ${esc(fmtPln(tot, cur))} (${esc(diffLbl)})</span>
              <span class="payer-split-status-actions">
                <button type="button" class="btn btn-secondary btn-xs" data-ps-fix="scale">⚖️ Przelicz (${esc(_fmtPctShort(st.pct1))}/${esc(_fmtPctShort(st.pct2))})</button>
                <button type="button" class="btn btn-secondary btn-xs" data-ps-fix="bal-b">✨ Wyrównaj ${esc(nameB)}</button>
                ${sumA > 0 ? `<button type="button" class="btn btn-ghost btn-xs" data-ps-fix="set-total">Ustaw sumę ${esc(fmtPln(sumA, cur))}</button>` : ""}
              </span>`;
          }
        }
      }

      updateToggleButton();
    }

    function setEnabled(next) {
      const want = Boolean(next);
      if (want && !st.enabled) {
        const selVal = String(getSel()?.value || "").toLowerCase();
        const adults = _getHouseholdAdults();
        if (selVal && adults.some((a) => a.id === selVal)) {
          st.p1 = selVal;
          const other = adults.find((a) => a.id !== selVal);
          if (other) st.p2 = other.id;
        }
        ensureMounted();
        populateResidentSelects();
        if (st.mode === "amount") {
          const tot = getTotalAmount();
          if (tot !== null && !st.amt1 && !st.amt2) {
            const a1 = _round2((tot * st.pct1) / 100);
            st.amt1 = _fmtSplitNum(a1, true);
            st.amt2 = _fmtSplitNum(_round2(tot - a1), true);
          }
        }
      }
      st.enabled = want;
      refreshView();
    }

    function reset(defaultPayer = null) {
      const adults = _getHouseholdAdults();
      st.enabled = false;
      st.mode = "percent";
      st.p1 = defaultPayer && adults.some((a) => a.id === defaultPayer) ? defaultPayer : (adults[0]?.id || "przemek");
      st.p2 = (adults.find((a) => a.id !== st.p1) || adults[1] || { id: "marta" }).id;
      st.pct1 = 50;
      st.pct2 = 50;
      st.amt1 = "";
      st.amt2 = "";
      st.currencyOverride = null;
      if (els) populateResidentSelects();
      refreshView();
    }

    function loadFromItem(item) {
      st.currencyOverride = item?.currency || null;
      const splits = Array.isArray(item?.payer_splits) ? item.payer_splits : [];
      if (splits.length >= 2) {
        const s0 = splits[0];
        const s1 = splits[1];
        st.p1 = String(s0.payer || "przemek").toLowerCase();
        st.p2 = String(s1.payer || "marta").toLowerCase();
        const savedMode = String(s0.mode || "percent").toLowerCase();
        st.mode = savedMode === "amount" && !isVariable() ? "amount" : "percent";
        st.pct1 = s0.pct != null ? _round2(Number(s0.pct)) : 50;
        st.pct2 = _round2(100 - st.pct1);
        const tot = getTotalAmount();
        if (s0.amount != null && s1.amount != null) {
          st.amt1 = _fmtSplitNum(Number(s0.amount), true);
          st.amt2 = _fmtSplitNum(Number(s1.amount), true);
        } else if (tot !== null) {
          const a1 = _round2((tot * st.pct1) / 100);
          st.amt1 = _fmtSplitNum(a1, true);
          st.amt2 = _fmtSplitNum(_round2(tot - a1), true);
        } else {
          st.amt1 = "";
          st.amt2 = "";
        }
        st.enabled = true;
        ensureMounted();
        populateResidentSelects();
        refreshView();
      } else {
        reset(item?.paid_by || null);
      }
    }

    function getPayload() {
      const selVal = getSel()?.value || _getHouseholdAdults()[0]?.id || "przemek";
      if (!st.enabled) {
        return { ok: true, paid_by: selVal, payer_splits: [] };
      }
      if (st.mode === "percent") {
        const p1 = _round2(st.pct1);
        const p2 = _round2(st.pct2);
        if (Math.abs(p1 + p2 - 100) > 0.5) {
          return { ok: false, error: `Suma udziałów procentowych musi wynosić 100% (aktualnie ${_fmtPctShort(p1 + p2)}).` };
        }
        if (p1 <= 0 && p2 > 0) return { ok: true, paid_by: st.p2, payer_splits: [] };
        if (p2 <= 0 && p1 > 0) return { ok: true, paid_by: st.p1, payer_splits: [] };
        const lead = p1 >= p2 ? st.p1 : st.p2;
        return {
          ok: true,
          paid_by: lead,
          payer_splits: [
            { payer: st.p1, mode: "percent", pct: p1 },
            { payer: st.p2, mode: "percent", pct: p2 },
          ],
        };
      }
      // Amount mode
      const a1 = _parsePlNum(st.amt1);
      const a2 = _parsePlNum(st.amt2);
      if (a1 === null || a2 === null) {
        return { ok: false, error: "Podaj obie kwoty w podziale płatników (albo przełącz na %)." };
      }
      const sumA = _round2(a1 + a2);
      let tot = getTotalAmount();
      if (tot === null && sumA > 0) {
        const amtEl = getAmtEl();
        if (amtEl) amtEl.value = _fmtSplitNum(sumA, true);
        tot = sumA;
      }
      if (tot === null || sumA <= 0) {
        return { ok: false, error: "Kwota podziału musi być większa od 0." };
      }
      if (Math.abs(tot - sumA) > 0.02) {
        return {
          ok: false,
          error: `Suma kwot podziału (${fmtPln(sumA, getCurrency())}) nie zgadza się z kwotą wydatku (${fmtPln(tot, getCurrency())}). Kliknij „Przelicz” lub „Wyrównaj”.`,
        };
      }
      if (a1 <= 0 && a2 > 0) return { ok: true, paid_by: st.p2, payer_splits: [] };
      if (a2 <= 0 && a1 > 0) return { ok: true, paid_by: st.p1, payer_splits: [] };
      const lead = a1 >= a2 ? st.p1 : st.p2;
      return {
        ok: true,
        paid_by: lead,
        payer_splits: [
          { payer: st.p1, mode: "amount", amount: _round2(a1) },
          { payer: st.p2, mode: "amount", amount: _round2(a2) },
        ],
      };
    }

    function bindExternalListeners() {
      const boundKey = `psBound_${String(cfg.idPrefix || "x").replace(/[^a-zA-Z0-9_]/g, "_")}`;
      const btn = getBtn();
      if (btn && !btn.dataset.psBound) {
        btn.dataset.psBound = "1";
        btn.addEventListener("click", () => setEnabled(!st.enabled));
      }
      const amtEl = getAmtEl();
      if (amtEl && !amtEl.dataset[boundKey]) {
        amtEl.dataset[boundKey] = "1";
        amtEl.addEventListener("input", () => { if (st.enabled) refreshView(); });
        amtEl.addEventListener("change", () => { if (st.enabled) refreshView(); });
      }
      const curEl = getCurEl();
      if (curEl && !curEl.dataset[boundKey]) {
        curEl.dataset[boundKey] = "1";
        curEl.addEventListener("change", () => { if (st.enabled) refreshView(); });
      }
      const varEl = getVarEl();
      if (varEl && !varEl.dataset[boundKey]) {
        varEl.dataset[boundKey] = "1";
        varEl.addEventListener("change", () => { if (st.enabled) refreshView(); });
      }
    }

    function refreshAdults() {
      if (els) {
        populateResidentSelects();
        if (st.enabled) refreshView();
      }
    }

    bindExternalListeners();
    return {
      setEnabled,
      reset,
      loadFromItem,
      getPayload,
      refreshAdults,
      syncExternal: () => { if (st.enabled) refreshView(); },
      isEnabled: () => st.enabled,
    };
  }

  function initAllPayerSplitControllers() {
    if (!payerSplitControllers.expAdd && $("#exp-add-split-btn")) {
      payerSplitControllers.expAdd = createPayerSplitController({
        idPrefix: "exp-add",
        payerSelectSel: "#exp-add-payer",
        toggleBtnSel: "#exp-add-split-btn",
        panelSel: "#exp-add-payer-split-panel",
        amountInputSel: "#exp-add-amount",
        currencySelectSel: "#exp-add-currency",
      });
    }
    if (!payerSplitControllers.recAdd && $("#rec-add-split-btn")) {
      payerSplitControllers.recAdd = createPayerSplitController({
        idPrefix: "rec-add",
        payerSelectSel: "#rec-add-payer",
        toggleBtnSel: "#rec-add-split-btn",
        panelSel: "#rec-add-payer-split-panel",
        amountInputSel: "#rec-add-amount",
        currencySelectSel: "#rec-add-currency",
        variableCheckboxSel: "#rec-add-variable",
      });
    }
    if (!payerSplitControllers.expEdit && $("#exp-edit-split-btn")) {
      payerSplitControllers.expEdit = createPayerSplitController({
        idPrefix: "exp-edit",
        payerSelectSel: "#exp-edit-payer",
        toggleBtnSel: "#exp-edit-split-btn",
        panelSel: "#exp-edit-payer-split-panel",
        amountInputSel: "#exp-edit-amount",
        currencySelectSel: "#exp-edit-currency",
      });
    }
    if (!payerSplitControllers.recEdit && $("#rec-edit-split-btn")) {
      payerSplitControllers.recEdit = createPayerSplitController({
        idPrefix: "rec-edit",
        payerSelectSel: "#rec-edit-payer",
        toggleBtnSel: "#rec-edit-split-btn",
        panelSel: "#rec-edit-payer-split-panel",
        amountInputSel: "#rec-edit-amount",
        currencySelectSel: "#rec-edit-currency",
        variableCheckboxSel: "#rec-edit-variable",
      });
    }
    if (!payerSplitControllers.recLog && $("#rec-log-split-btn")) {
      payerSplitControllers.recLog = createPayerSplitController({
        idPrefix: "rec-log",
        payerSelectSel: "#rec-log-payer",
        toggleBtnSel: "#rec-log-split-btn",
        panelSel: "#rec-log-payer-split-panel",
        amountInputSel: "#rec-log-amount",
      });
    }
  }

  function refreshHouseholdPayers() {
    Object.values(payerSplitControllers).forEach((ctrl) => {
      try { ctrl?.refreshAdults?.(); } catch (_e) {}
    });
  }

  function benLbl(b, fallbackLabel) {
    const k = String(b || "wspolne").toLowerCase();
    return BEN_LABELS[k] || `🎯 ${fallbackLabel || k}`;
  }

  function shiftMonthIso(ym, deltaMonths) {
    const m = String(ym || currentMonthIso()).match(/^(\d{4})-(\d{2})$/);
    const y = m ? Number(m[1]) : new Date().getFullYear();
    const mo = m ? Number(m[2]) - 1 : new Date().getMonth();
    const d = new Date(y, mo + deltaMonths, 1);
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
  }

  function currentMonthIso() {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
  }

  function todayIso() {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  }

  function readFileAsDataUrl(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || ""));
      reader.onerror = () => reject(new Error("Nie udało się odczytać pliku"));
      reader.readAsDataURL(file);
    });
  }

  let shoppingCache = null;
  let expensesCache = null;
  let vehiclesCache = null;
  let lastScanSuggested = null;
  let activeAddMode = "purchases";
  let pendingReceiptItems = [];
  let purchaseCategoriesCatalog = [];
  let shoppingAnalyticsState = {
    preset: "all",
    period_mode: "all",
    month: "",
    year: "",
    date_from: "",
    date_to: "",
    group: "all",
    merchant: "",
    scope: "",
  };
  let shoppingAnalyticsCache = null;

  const DEFAULT_PURCHASE_CATEGORIES = [
    { id: "warzywa_owoce", label: "Warzywa i owoce", icon: "🥬", group: "food", color: "#22c55e" },
    { id: "mieso_wedliny", label: "Mięso i wędliny", icon: "🥩", group: "food", color: "#ef4444" },
    { id: "ryby_owoce_morza", label: "Ryby i owoce morza", icon: "🐟", group: "food", color: "#06b6d4" },
    { id: "nabial_jaja", label: "Nabiał i jaja", icon: "🥛", group: "food", color: "#38bdf8" },
    { id: "pieczywo", label: "Pieczywo", icon: "🥖", group: "food", color: "#f59e0b" },
    { id: "spizarnia_sypkie", label: "Spiżarnia, sypkie i przetwory", icon: "🍝", group: "food", color: "#eab308" },
    { id: "slodycze_przekaski", label: "Słodycze i przekąski", icon: "🍫", group: "food", color: "#ec4899" },
    { id: "napoje", label: "Napoje", icon: "🥤", group: "food", color: "#3b82f6" },
    { id: "dania_gotowe", label: "Dania gotowe i mrożonki", icon: "🍱", group: "food", color: "#fb923c" },
    { id: "alkohol", label: "Alkohol", icon: "🍷", group: "food", color: "#a855f7" },
    { id: "chemia_domowa", label: "Chemia domowa", icon: "🧹", group: "non_food", color: "#14b8a6" },
    { id: "higiena_kosmetyki", label: "Higiena i kosmetyki", icon: "🧴", group: "non_food", color: "#2dd4bf" },
    { id: "zabawki_gry", label: "Zabawki i gry", icon: "🧸", group: "non_food", color: "#f472b6" },
    { id: "dziecko_niemowle", label: "Dziecko i szkoła", icon: "👶", group: "non_food", color: "#c084fc" },
    { id: "dom_narzedzia_agd", label: "Dom, narzędzia i AGD", icon: "🔧", group: "non_food", color: "#f97316" },
    { id: "ubrania_obuwie", label: "Ubrania i obuwie", icon: "👕", group: "non_food", color: "#6366f1" },
    { id: "apteka_zdrowie", label: "Apteka i zdrowie", icon: "💊", group: "non_food", color: "#10b981" },
    { id: "kaucje_opakowania", label: "Opakowania, torby i kaucje", icon: "♻️", group: "non_food", color: "#64748b" },
    { id: "inne", label: "Inne", icon: "📦", group: "non_food", color: "#94a3b8" },
  ];

  function getPurchaseCategoriesCatalog() {
    return purchaseCategoriesCatalog.length ? purchaseCategoriesCatalog : DEFAULT_PURCHASE_CATEGORIES;
  }

  function purchaseCatOptionsHtml(selectedId, includeAuto = true) {
    const cats = getPurchaseCategoriesCatalog();
    const cur = String(selectedId || "").trim().toLowerCase();
    const foodOpts = cats
      .filter((c) => c.group === "food")
      .map((c) => `<option value="${esc(c.id)}"${c.id === cur ? " selected" : ""}>${c.icon} ${esc(c.label)}</option>`)
      .join("");
    const nonFoodOpts = cats
      .filter((c) => c.group !== "food")
      .map((c) => `<option value="${esc(c.id)}"${c.id === cur ? " selected" : ""}>${c.icon} ${esc(c.label)}</option>`)
      .join("");
    return `${includeAuto ? `<option value=""${!cur ? " selected" : ""}>🤖 Auto</option>` : ""}<optgroup label="🍎 Spożywcze">${foodOpts}</optgroup><optgroup label="🧴 Pozaspożywcze">${nonFoodOpts}</optgroup>`;
  }

  // =========================================================================
  // 1. SHOPPING LIST TAB (#tab-shopping)
  // =========================================================================

  async function loadShoppingTab(subtab = null) {
    if (subtab === "pantry") {
      await loadPantryPanel();
      return;
    }
    if (subtab === "analytics") {
      await loadShoppingAnalyticsPanel();
      return;
    }
    const tbody = $("#shopping-items-tbody");
    if (!tbody) return;
    const status = $("#shop-filter-status")?.value || "all";
    const category = $("#shop-filter-cat")?.value || "all";
    const store = $("#shop-filter-store")?.value || "all";
    const scope = $("#shop-filter-scope")?.value || "";
    const qs = new URLSearchParams();
    if (status) qs.set("status", status);
    if (category && category !== "all") qs.set("category", category);
    if (store && store !== "all") qs.set("store", store);
    if (scope) qs.set("scope", scope);

    try {
      const data = await apiJson(`/api/shopping?${qs.toString()}`);
      shoppingCache = data;
      renderShoppingView(data);
    } catch (err) {
      tbody.innerHTML = `<tr><td colspan="7" class="alert alert-err">Błąd ładowania listy zakupów: ${esc(err.message)}</td></tr>`;
    }
  }

  function renderShoppingView(data) {
    const s = data.summary || {};
    const pills = $("#shop-summary-pills");
    if (pills) {
      const sb = data.signal_board;
      const sbLbl = sb
        ? `📲 Tablica Signal: edytowano ${sb.edit_count ?? 0}× (${fmtTime(sb.updated_at)})`
        : data.household_group
        ? `📲 Grupa domowa: ${data.household_group.name} (gotowa)`
        : "📲 Brak grupy domowej Signal";
      pills.innerHTML = [
        `<span class="pill pill-blue">🛒 Do kupienia: <strong>${s.open_count ?? 0}</strong></span>`,
        `<span class="pill ${(s.urgent_count || 0) > 0 ? "pill-warn" : "pill-muted"}">⚡ Pilne: <strong>${s.urgent_count ?? 0}</strong></span>`,
        `<span class="pill pill-ok">✅ Kupione (7 dni): <strong>${s.bought_7d ?? 0}</strong></span>`,
        s.estimated_total_pln > 0
          ? `<span class="pill pill-muted">💵 Szacunkowo: <strong>${fmtPln(s.estimated_total_pln)}</strong></span>`
          : "",
        `<span class="pill pill-muted" title="Edycja tej samej wiadomości na czacie domowym bez spamu">${esc(sbLbl)}</span>`,
      ].join("");
    }

    // Update store filter dropdown preserving single or multi-select value
    const storeSel = $("#shop-filter-store");
    if (storeSel && Array.isArray(data.stores)) {
      const curVal = storeSel.value || "all";
      const opts = ['<option value="all">Wszystkie sklepy</option>'].concat(
        data.stores.map((st) => `<option value="${esc(st)}">${esc(st)}</option>`)
      );
      storeSel.innerHTML = opts.join("");
      if (window.AlfredListKit?.restoreSelectValue) {
        window.AlfredListKit.restoreSelectValue(storeSel, curVal, "all");
      } else {
        storeSel.value = data.stores.includes(curVal) ? curVal : "all";
      }
    }

    // Show vault scope selector only in DEBUG mode
    document.querySelectorAll(".ledger-vault-opt").forEach((el) => {
      el.hidden = !data.debug_mode;
    });

    const tbody = $("#shopping-items-tbody");
    const items = data.items || [];
    if (!items.length) {
      tbody.innerHTML = `<tr><td colspan="7" class="muted-note">Brak pozycji spełniających filtry. Dodaj produkt powyżej albo powiedz Alfredowi: „Alfred, dodaj mleko do listy zakupów”.</td></tr>`;
      return;
    }

    tbody.innerHTML = items
      .map((it) => {
        const isBought = it.status === "bought";
        const isUrgent = it.priority === "urgent";
        const qtyTxt = [it.quantity, it.unit].filter(Boolean).join(" ");
        const priceTxt = it.estimated_price != null ? `<div class="muted-note" style="font-size:11px">~${fmtPln(it.estimated_price, it.currency)}</div>` : "";
        const l3Badge = it.l3_fact_id
          ? `<span class="pill pill-muted" style="font-size:10px;padding:1px 5px" title="Zsynchronizowane w pamięci L3 (kategoria: shopping)">🧠 L3 #${it.l3_fact_id}</span>`
          : "";
        return `<tr data-shop-id="${it.item_id}" data-shop-status="${esc(it.status)}" style="${isBought ? "opacity:.65" : ""}">
          <td style="white-space:nowrap">${fmtTime(it.created_at)}</td>
          <td>
            <div style="display:flex;align-items:center;gap:6px">
              <button type="button" class="btn btn-secondary btn-sm" data-shop-toggle="${it.item_id}" data-next-status="${isBought ? "open" : "bought"}" title="${isBought ? "Przywróć do kupienia" : "Oznacz jako kupione"}" style="padding:2px 6px">${isBought ? "✅" : "☐"}</button>
              <div>
                <div style="font-weight:600;${isBought ? "text-decoration:line-through" : ""}">${esc(it.name)}${isUrgent ? ' <span class="pill pill-warn" style="font-size:10px;padding:1px 5px">⚡ PILNE</span>' : ""}</div>
                ${it.note ? `<div class="muted-note" style="font-size:11px">${esc(it.note)}</div>` : ""}
              </div>
            </div>
          </td>
          <td>${qtyTxt ? `<strong>${esc(qtyTxt)}</strong>` : '<span class="muted-note">—</span>'}${priceTxt}</td>
          <td><span class="pill pill-muted">${esc(it.category)}</span>${it.store ? ` <span class="pill pill-blue">🏪 ${esc(it.store)}</span>` : ""}</td>
          <td>${scopePillHtml(it.scope)}<div class="muted-note" style="font-size:11px">${esc(it.added_by)} • ${esc(it.source)}</div></td>
          <td>${isBought ? '<span class="pill pill-ok">Kupione</span>' : '<span class="pill pill-blue">Do kupienia</span>'} ${l3Badge}</td>
          <td style="white-space:nowrap">
            <div class="btn-row" style="gap:4px">
              <button type="button" class="btn btn-secondary btn-sm" data-shop-prio="${it.item_id}" data-next-prio="${isUrgent ? "normal" : "urgent"}" title="Przełącz priorytet pilny">⚡</button>
              <button type="button" class="btn btn-secondary btn-sm" data-shop-to-exp="${it.item_id}" title="Odhacz i zapisz jako wydatek">💸</button>
              <button type="button" class="btn btn-secondary btn-sm" data-shop-edit="${it.item_id}" title="Edytuj">✏️</button>
              <button type="button" class="btn btn-danger btn-sm" data-shop-del="${it.item_id}" title="Usuń">🗑️</button>
            </div>
          </td>
        </tr>`;
      })
      .join("");
  }

  // =========================================================================
  // 2. EXPENSES TAB (#tab-expenses: overview / single / recurring)
  // =========================================================================

  let activeOverviewPreset = "cur_month";

  function shiftDaysIso(isoStr, deltaDays) {
    const base = isoStr && /^\d{4}-\d{2}-\d{2}$/.test(isoStr) ? new Date(`${isoStr}T12:00:00`) : new Date();
    base.setDate(base.getDate() + deltaDays);
    const y = base.getFullYear();
    const m = String(base.getMonth() + 1).padStart(2, "0");
    const d = String(base.getDate()).padStart(2, "0");
    return `${y}-${m}-${d}`;
  }

  function highlightOverviewPreset(presetKey) {
    activeOverviewPreset = presetKey || "";
    document.querySelectorAll("#exp-ov-presets [data-exp-preset]").forEach((btn) => {
      const isAct = btn.dataset.expPreset === activeOverviewPreset;
      btn.classList.toggle("btn-primary", isAct);
      btn.classList.toggle("btn-secondary", !isAct);
    });
  }

  function syncOverviewPeriodControls() {
    const mode = $("#exp-ov-period-mode")?.value || "month";
    $("#exp-ov-month-wrap")?.classList.toggle("hidden", mode !== "month");
    $("#exp-ov-year-wrap")?.classList.toggle("hidden", mode !== "year");
    $("#exp-ov-range-wrap")?.classList.toggle("hidden", mode !== "range");
    const monthInp = $("#exp-month-picker");
    if (monthInp && !monthInp.value) monthInp.value = currentMonthIso();
    const yearInp = $("#exp-year-picker");
    if (yearInp && !yearInp.value) yearInp.value = String(new Date().getFullYear());
    const dfInp = $("#exp-ov-date-from");
    const dtInp = $("#exp-ov-date-to");
    if (mode === "range") {
      if (dtInp && !dtInp.value) dtInp.value = todayIso();
      if (dfInp && !dfInp.value) dfInp.value = shiftDaysIso(dtInp?.value || todayIso(), -89);
    }
  }

  function applyOverviewPreset(preset) {
    const modeSel = $("#exp-ov-period-mode");
    const monthInp = $("#exp-month-picker");
    const yearInp = $("#exp-year-picker");
    const dfInp = $("#exp-ov-date-from");
    const dtInp = $("#exp-ov-date-to");
    const todayStr = todayIso();
    const curM = currentMonthIso();
    const curY = new Date().getFullYear();

    if (preset === "cur_month") {
      if (modeSel) modeSel.value = "month";
      if (monthInp) monthInp.value = curM;
    } else if (preset === "prev_month") {
      if (modeSel) modeSel.value = "month";
      if (monthInp) monthInp.value = shiftMonthIso(curM, -1);
    } else if (preset === "last_30d") {
      if (modeSel) modeSel.value = "range";
      if (dfInp) dfInp.value = shiftDaysIso(todayStr, -29);
      if (dtInp) dtInp.value = todayStr;
    } else if (preset === "last_90d") {
      if (modeSel) modeSel.value = "range";
      if (dfInp) dfInp.value = shiftDaysIso(todayStr, -89);
      if (dtInp) dtInp.value = todayStr;
    } else if (preset === "ytd") {
      if (modeSel) modeSel.value = "range";
      if (dfInp) dfInp.value = `${curY}-01-01`;
      if (dtInp) dtInp.value = todayStr;
    } else if (preset === "cur_year") {
      if (modeSel) modeSel.value = "year";
      if (yearInp) yearInp.value = String(curY);
    } else if (preset === "prev_year") {
      if (modeSel) modeSel.value = "year";
      if (yearInp) yearInp.value = String(curY - 1);
    } else if (preset === "last_365d") {
      if (modeSel) modeSel.value = "range";
      if (dfInp) dfInp.value = shiftDaysIso(todayStr, -364);
      if (dtInp) dtInp.value = todayStr;
    } else if (preset === "all") {
      if (modeSel) modeSel.value = "all";
    }
    syncOverviewPeriodControls();
    highlightOverviewPreset(preset);
    return loadExpensesOverviewOnly();
  }

  function buildOverviewPeriodParams(qs) {
    syncOverviewPeriodControls();
    const mode = $("#exp-ov-period-mode")?.value || "month";
    qs.set("ov_mode", mode);
    if (mode === "month") {
      qs.set("ov_month", $("#exp-month-picker")?.value || currentMonthIso());
    } else if (mode === "year") {
      qs.set("ov_year", $("#exp-year-picker")?.value || String(new Date().getFullYear()));
    } else if (mode === "range") {
      const df = $("#exp-ov-date-from")?.value || "";
      const dt = $("#exp-ov-date-to")?.value || "";
      if (df) qs.set("ov_date_from", df);
      if (dt) qs.set("ov_date_to", dt);
    }
    const ovScope = $("#exp-filter-scope")?.value || "";
    if (ovScope) qs.set("ov_scope", ovScope);
    return qs;
  }

  function buildSingleExpensesParams(qs) {
    const sec = $("#exp-filter-section")?.value || "purchases";
    const sScope = $("#exp-single-filter-scope")?.value || "";
    const cat = $("#exp-filter-cat")?.value || "all";
    const docType = $("#exp-filter-doc-type")?.value || "all";
    const payer = $("#exp-filter-payer")?.value || "all";
    const ben = $("#exp-filter-ben")?.value || "all";
    const src = $("#exp-filter-source")?.value || "all";
    if (sec) qs.set("section", sec);
    if (sScope) qs.set("single_scope", sScope);
    if (cat && cat !== "all") qs.set("category", cat);
    if (docType && docType !== "all") qs.set("document_type", docType);
    if (payer && payer !== "all") qs.set("paid_by", payer);
    if (ben && ben !== "all") qs.set("beneficiary", ben);
    if (src && src !== "all") qs.set("source", src);
    return qs;
  }

  function buildExpensesFilterQuery() {
    const qs = new URLSearchParams();
    buildOverviewPeriodParams(qs);
    buildSingleExpensesParams(qs);
    return qs;
  }

  function syncVehicleSelectOptions(vehicles) {
    const list = Array.isArray(vehicles) ? vehicles : [];
    const vehOptionHtml = list
      .map((v) => {
        const ico = VEH_TYPE_ICONS[v.vehicle_type] || "🚗";
        const pl = v.license_plate ? ` (${v.license_plate})` : "";
        return `<option value="${v.vehicle_id}">${ico} ${esc(v.name)}${esc(pl)}</option>`;
      })
      .join("");

    [
      { id: "#exp-add-vehicle-id", empty: "🚗 Bez przypisanego pojazdu" },
      { id: "#rec-add-vehicle-id", empty: "🚗 Bez pojazdu (opcj.)" },
      { id: "#exp-edit-vehicle-id", empty: "Bez pojazdu" },
      { id: "#rec-edit-vehicle-id", empty: "Bez pojazdu" },
    ].forEach(({ id, empty }) => {
      const sel = $(id);
      if (!sel) return;
      const prev = sel.value;
      sel.innerHTML = `<option value="">${esc(empty)}</option>${vehOptionHtml}`;
      if (prev && Array.from(sel.options).some((o) => o.value === prev)) sel.value = prev;
    });

    const fVeh = $("#veh-filter-vehicle");
    if (fVeh) {
      const prev = fVeh.value || "all";
      fVeh.innerHTML = `<option value="all">🚗 Wszystkie pojazdy</option>${vehOptionHtml}<option value="unassigned">❓ Bez przypisanego pojazdu</option>`;
      if (window.AlfredListKit?.restoreSelectValue) {
        window.AlfredListKit.restoreSelectValue(fVeh, prev, "all");
      } else if (Array.from(fVeh.options).some((o) => o.value === prev)) {
        fVeh.value = prev;
      }
    }
  }

  function setAddExpenseMode(mode, opts = {}) {
    const valid = ["purchases", "bill_onetime", "bill_recurring", "vehicles"];
    const m = valid.includes(mode) ? mode : "purchases";
    activeAddMode = m;

    document.querySelectorAll("#exp-add-mode-bar [data-add-mode]").forEach((btn) => {
      const act = btn.dataset.addMode === m;
      btn.classList.toggle("active", act);
      btn.classList.toggle("btn-primary", act);
      btn.classList.toggle("btn-secondary", !act);
    });

    const isRec = m === "bill_recurring";
    $("#exp-add-form")?.classList.toggle("hidden", isRec);
    $("#rec-add-form")?.classList.toggle("hidden", !isRec);
    $("#exp-add-vehicle-fields")?.classList.toggle("hidden", m !== "vehicles");
    $("#exp-add-bill-onetime-opts")?.classList.toggle("hidden", m !== "bill_onetime");

    const secInp = $("#exp-add-section");
    if (secInp) secInp.value = m === "vehicles" ? "vehicles" : (m === "bill_onetime" ? "bills" : "purchases");

    const submitBtn = $("#btn-exp-add-submit");
    if (submitBtn) {
      if (m === "vehicles") submitBtn.textContent = "🚗 Zapisz koszt pojazdu";
      else if (m === "bill_onetime") {
        const sched = !!$("#exp-add-bill-schedule")?.checked;
        submitBtn.textContent = sched ? "📅 Zaplanuj jednorazową opłatę" : "🧾 Zapisz opłatę jednorazową";
      } else {
        submitBtn.textContent = "➕ Zapisz wydatek";
      }
    }

    if (!opts.keepDefaults) {
      if (m === "vehicles") {
        if ($("#exp-add-cat") && !$("#exp-add-cat").value) $("#exp-add-cat").value = "transport i auto";
        if (opts.vehicleId && $("#exp-add-vehicle-id")) $("#exp-add-vehicle-id").value = String(opts.vehicleId);
      } else if (m === "bill_onetime") {
        if ($("#exp-add-cat") && !$("#exp-add-cat").value) $("#exp-add-cat").value = "dom i rachunki";
        if ($("#exp-add-ben") && $("#exp-add-ben").value === "wspolne") $("#exp-add-ben").value = "dom";
        if ($("#exp-add-doc-type") && $("#exp-add-doc-type").value === "manual") $("#exp-add-doc-type").value = "bill";
      }
    }
    const targetSel = $("#exp-receipt-target-section");
    if (opts.syncDropzone && targetSel && targetSel.value !== "auto") {
      targetSel.value = m === "vehicles" ? "vehicles" : (m === "bill_onetime" || m === "bill_recurring" ? "bills" : "purchases");
    }
  }

  function findExpenseById(expenseId) {
    const id = Number(expenseId);
    const pools = [
      expensesCache?.expenses || [],
      expensesCache?.bills_history || [],
      vehiclesCache?.expenses || [],
      utilitiesCache?.invoices || [],
    ];
    for (const pool of pools) {
      const hit = pool.find((x) => x.expense_id === id);
      if (hit) return hit;
    }
    return null;
  }

  async function loadExpensesOverviewOnly() {
    const qs = buildExpensesFilterQuery();
    try {
      const data = await apiJson(`/api/expenses/overview?${qs.toString()}`);
      if (expensesCache) {
        expensesCache.analytics = data.analytics;
        expensesCache.debug_mode = data.debug_mode;
        if (Array.isArray(data.vehicles)) expensesCache.vehicles = data.vehicles;
      } else {
        expensesCache = data;
      }
      renderExpensesOverview(data);
    } catch (err) {
      const kpi = $("#exp-kpi-cards");
      if (kpi) kpi.innerHTML = `<div class="alert alert-err" style="grid-column:1/-1">Błąd ładowania podsumowania wydatków: ${esc(err.message)}</div>`;
    }
  }

  async function loadSingleExpensesOnly() {
    const qs = buildExpensesFilterQuery();
    try {
      const data = await apiJson(`/api/expenses/overview?${qs.toString()}`);
      if (expensesCache) {
        expensesCache.expenses = data.expenses;
        if (Array.isArray(data.vehicles)) expensesCache.vehicles = data.vehicles;
      } else {
        expensesCache = data;
      }
      renderSingleExpensesTable(data);
    } catch (err) {
      const tbody = $("#expenses-single-tbody");
      if (tbody) tbody.innerHTML = `<tr><td colspan="7" class="alert alert-err">Błąd ładowania zakupów i wydatków: ${esc(err.message)}</td></tr>`;
    }
  }

  async function loadExpensesTab(subtab = null) {
    syncOverviewPeriodControls();
    const dateInp = $("#exp-add-date");
    if (dateInp && !dateInp.value) dateInp.value = todayIso();
    const recDueInp = $("#rec-add-due-date");
    if (recDueInp && !recDueInp.value) recDueInp.value = todayIso();
    const effSub = subtab || (typeof activeSubtabs === "object" ? activeSubtabs.expenses : null) || "overview";

    if (effSub === "ereceipts") {
      loadEReceiptsPanel().catch(() => {});
      return;
    }
    if (effSub === "vehicles") {
      await loadVehiclesPanel();
      return;
    }
    if (effSub === "utilities") {
      await loadUtilitiesPanel();
      return;
    }
    const qs = buildExpensesFilterQuery();
    try {
      const data = await apiJson(`/api/expenses/overview?${qs.toString()}`);
      expensesCache = data;
      if (data.household && window.AlfredHousehold) window.AlfredHousehold.set(data.household);
      if (Array.isArray(data.vehicles)) syncVehicleSelectOptions(data.vehicles);
      if (data.receipt_ocr_config) {
        const engEl = $("#exp-receipt-ocr-engine");
        if (engEl && data.receipt_ocr_config.engine) engEl.value = data.receipt_ocr_config.engine;
        const vEl = $("#exp-receipt-vault-local");
        if (vEl && typeof data.receipt_ocr_config.vault_local_only === "boolean") vEl.checked = data.receipt_ocr_config.vault_local_only;
      }
      document.querySelectorAll(".ledger-vault-opt").forEach((el) => {
        el.hidden = !data.debug_mode;
      });
      if (effSub === "overview" || !subtab) renderExpensesOverview(data);
      if (effSub === "single" || !subtab) renderSingleExpensesTable(data);
      if (effSub === "recurring" || !subtab) {
        renderRecurringExpensesTable(data);
        renderBillsHistoryTable(data);
      }
    } catch (err) {
      const kpi = $("#exp-kpi-cards");
      if (kpi) kpi.innerHTML = `<div class="alert alert-err" style="grid-column:1/-1">Błąd ładowania wydatków: ${esc(err.message)}</div>`;
    }
  }

  const expTrendSeriesFilter = { purchases: true, media: true, bills: true };
  let lastExpTrendAnalytics = null;

  function renderExpensesTrendChart(an, refocusId) {
    if (!an) return;
    lastExpTrendAnalytics = an;

    const showPurch = !!expTrendSeriesFilter.purchases;
    const showMedia = !!expTrendSeriesFilter.media;
    const showBills = !!expTrendSeriesFilter.bills;
    const trendTitleEl = $("#exp-trend-title");
    if (trendTitleEl) {
      let baseTitle = an.trend_title || "Trend miesięczny — Zakupy, Media i Opłaty (PLN)";
      const activeNames = [];
      if (showPurch) activeNames.push("Zakupy");
      if (showMedia) activeNames.push("Media");
      if (showBills) activeNames.push("Opłaty");
      const activePhrase = activeNames.length === 3
        ? "Zakupy, Media i Opłaty"
        : (activeNames.length ? activeNames.join(" + ") : "brak zaznaczonych kategorii");
      baseTitle = baseTitle
        .replace("Zakupy, Media i Opłaty", activePhrase)
        .replace("Zakupy vs Opłaty", activePhrase);
      trendTitleEl.textContent = `📈 ${baseTitle}`;
    }

    const trendBox = $("#exp-trend-chart");
    if (!trendBox) return;

    if (!trendBox.dataset.trendBound) {
      trendBox.dataset.trendBound = "1";
      trendBox.addEventListener("change", (ev) => {
        const inp = ev.target && ev.target.closest ? ev.target.closest("input[data-exp-trend-series]") : null;
        if (!inp) return;
        const key = inp.dataset.expTrendSeries;
        if (key === "purchases" || key === "media" || key === "bills") {
          expTrendSeriesFilter[key] = !!inp.checked;
          if (lastExpTrendAnalytics) {
            renderExpensesTrendChart(lastExpTrendAnalytics, inp.id || "");
          }
        }
      });
    }

    const tr = an.trend || [];
    const points = tr.map((pt) => {
      const totalAll = Number(pt.total_pln || 0);
      const mediaVal = Number(pt.media_pln || 0);
      const billsVal = Number(pt.bills_pln || 0);
      const purchVal = pt.purchases_pln != null ? Number(pt.purchases_pln || 0) : Math.max(0, totalAll - billsVal - mediaVal);
      const vehVal = Number(pt.vehicles_pln || 0);
      const activePurch = showPurch ? Math.max(0, purchVal) : 0;
      const activeMedia = showMedia ? Math.max(0, mediaVal) : 0;
      const activeBills = showBills ? Math.max(0, billsVal) : 0;
      return {
        pt,
        totalAll,
        purchVal,
        mediaVal,
        billsVal,
        vehVal,
        activePurch,
        activeMedia,
        activeBills,
        dispVal: (showPurch ? purchVal : 0) + (showMedia ? mediaVal : 0) + (showBills ? billsVal : 0),
        stackVal: activePurch + activeMedia + activeBills,
      };
    });

    const sumPurch = points.reduce((acc, x) => acc + x.purchVal, 0);
    const sumMedia = points.reduce((acc, x) => acc + x.mediaVal, 0);
    const sumBills = points.reduce((acc, x) => acc + x.billsVal, 0);
    const visibleTotal = (showPurch ? sumPurch : 0) + (showMedia ? sumMedia : 0) + (showBills ? sumBills : 0);

    const legendHtml = `<div class="exp-trend-legend" role="group" aria-label="Filtr kategorii trendu miesięcznego">
      <label class="exp-trend-toggle exp-trend-toggle-purchases ${showPurch ? "is-on" : "is-off"}" title="Pokaż lub ukryj słupek Zakupy (paragony, faktury)">
        <input type="checkbox" id="exp-trend-chk-purchases" data-exp-trend-series="purchases" ${showPurch ? "checked" : ""} />
        <span class="exp-trend-swatch" style="background:#38bdf8"></span>
        <span class="exp-trend-toggle-txt"><strong>Zakupy</strong>: <strong>${fmtPln(sumPurch)}</strong></span>
      </label>
      <label class="exp-trend-toggle exp-trend-toggle-media ${showMedia ? "is-on" : "is-off"}" title="Pokaż lub ukryj słupek Media (prąd, woda, gaz)">
        <input type="checkbox" id="exp-trend-chk-media" data-exp-trend-series="media" ${showMedia ? "checked" : ""} />
        <span class="exp-trend-swatch" style="background:#10b981"></span>
        <span class="exp-trend-toggle-txt"><strong>Media</strong> <span class="exp-trend-toggle-sub">(prąd, woda, gaz)</span>: <strong>${fmtPln(sumMedia)}</strong></span>
      </label>
      <label class="exp-trend-toggle exp-trend-toggle-bills ${showBills ? "is-on" : "is-off"}" title="Pokaż lub ukryj słupek Opłaty (cykliczne i jednorazowe, bez mediów)">
        <input type="checkbox" id="exp-trend-chk-bills" data-exp-trend-series="bills" ${showBills ? "checked" : ""} />
        <span class="exp-trend-swatch" style="background:#f59e0b"></span>
        <span class="exp-trend-toggle-txt"><strong>Opłaty</strong>: <strong>${fmtPln(sumBills)}</strong></span>
      </label>
      <span class="exp-trend-visible-sum">Widoczne: <strong>${fmtPln(visibleTotal)}</strong></span>
    </div>`;

    const zeroBillsHint =
      showBills && sumBills <= 0 && Number(an.recurring_monthly_commitment_pln || 0) > 0
        ? `<div class="muted-note mt-6" style="font-size:11.5px">ℹ️ Brak zaksięgowanych opłat w tym okresie (zdefiniowane stałe opłaty: <strong>${fmtPln(an.recurring_monthly_commitment_pln)}/mies.</strong> — zaksięguj w zakładce <button type="button" class="btn btn-ghost btn-xs" style="padding:0 4px" onclick="switchTab('expenses','recurring')">🧾 Opłaty</button>).</div>`
        : "";

    if (!showPurch && !showMedia && !showBills) {
      trendBox.innerHTML = `${legendHtml}<div class="exp-trend-empty muted-note">Zaznacz co najmniej jedną kategorię powyżej (<strong>Zakupy</strong>, <strong>Media</strong> lub <strong>Opłaty</strong>), aby wyświetlić słupki.</div>`;
    } else {
      const maxV = Math.max(1, ...points.map((x) => x.stackVal));
      const w = 480;
      const h = 152;
      const baseY = 114;
      const maxH = 92;
      const bw = Math.floor((w - 20) / Math.max(1, points.length));
      const pFromYm = an.period_from ? String(an.period_from).slice(0, 7) : "";
      const pToYm = an.period_to ? String(an.period_to).slice(0, 7) : "";
      const dense = points.length > 8;

      const bars = points
        .map((item, i) => {
          const { pt, vehVal, activePurch, activeMedia, activeBills, dispVal, stackVal } = item;
          const x = 10 + i * bw;
          const inPeriod =
            an.period_mode === "all" ||
            (pFromYm && pToYm ? pt.month >= pFromYm && pt.month <= pToYm : pt.month === an.month);
          const barW = Math.max(11, bw - (dense ? 8 : 16));
          const barX = x + Math.floor((bw - barW) / 2);
          const lbl = _fmtMonthAxis(pt.month, an.period_mode === "year");

          const segDefs = [
            { key: "purchases", val: activePurch, color: inPeriod ? "#38bdf8" : "#475569", op: inPeriod ? "1" : "0.68" },
            { key: "media", val: activeMedia, color: inPeriod ? "#10b981" : "#065f46", op: inPeriod ? "1" : "0.74" },
            { key: "bills", val: activeBills, color: inPeriod ? "#f59e0b" : "#92400e", op: inPeriod ? "1" : "0.72" },
          ].filter((s) => s.val > 0);

          let heights = segDefs.map((s) => Math.max(3, Math.round((s.val / maxV) * maxH)));
          const sumH = heights.reduce((a, b) => a + b, 0);
          if (sumH > maxH) {
            const sc = maxH / sumH;
            heights = heights.map((hh) => Math.max(2, Math.round(hh * sc)));
          }
          const totalH = heights.reduce((a, b) => a + b, 0);

          const tipParts = [];
          const activeCount = (showPurch ? 1 : 0) + (showMedia ? 1 : 0) + (showBills ? 1 : 0);
          if (activeCount > 1) tipParts.push(`Łącznie ${fmtPln(dispVal)}`);
          if (showPurch) tipParts.push(`Zakupy: ${fmtPln(item.purchVal)}`);
          if (showMedia) tipParts.push(`Media: ${fmtPln(item.mediaVal)}`);
          if (showBills) tipParts.push(`Opłaty: ${fmtPln(item.billsVal)}`);
          const tip = `${fmtMonthOnly(pt.month)}: ${tipParts.join(" • ")}${showPurch && vehVal > 0 ? ` (w tym Pojazdy: ${fmtPln(vehVal)})` : ""}`;

          let rects = "";
          if (stackVal <= 0 || !segDefs.length) {
            rects = `<rect x="${barX}" y="${baseY - 2}" width="${barW}" height="2" rx="1" fill="#334155" opacity="0.6"/>`;
          } else {
            let curY = baseY;
            const parts = [];
            segDefs.forEach((seg, sIdx) => {
              const sh = heights[sIdx];
              const yTop = curY - sh;
              const isTop = sIdx === segDefs.length - 1;
              parts.push(`<rect x="${barX}" y="${yTop}" width="${barW}" height="${sh}" rx="${isTop ? 3 : 1.5}" fill="${seg.color}" opacity="${seg.op}"/>`);
              if (sIdx > 0) {
                parts.push(`<line x1="${barX}" y1="${curY}" x2="${barX + barW}" y2="${curY}" stroke="#0f172a" stroke-width="1"/>`);
              }
              curY = yTop;
            });
            rects = parts.join("\n");
          }
          const actualTopY = stackVal > 0 ? baseY - totalH : baseY - 2;
          return `<g>
            <title>${esc(tip)}</title>
            ${rects}
            <text x="${x + bw / 2}" y="${Math.max(11, actualTopY - 5)}" text-anchor="middle" fill="#cbd5e1" font-size="${dense ? "8.5" : "10"}">${dispVal > 0 ? Math.round(dispVal) : "0"}</text>
            <text x="${x + bw / 2}" y="134" text-anchor="middle" fill="#94a3b8" font-size="${dense ? "9" : "10"}">${esc(lbl)}</text>
          </g>`;
        })
        .join("");

      trendBox.innerHTML = `${legendHtml}<svg viewBox="0 0 ${w} ${h}" style="width:100%;max-width:540px;height:152px;display:block">
        <line x1="8" y1="${baseY}" x2="${w - 8}" y2="${baseY}" stroke="rgba(148,163,184,0.22)" stroke-width="1"/>
        ${bars}
      </svg>${zeroBillsHint}`;
    }

    if (refocusId) {
      const el = document.getElementById(refocusId);
      if (el && typeof el.focus === "function") el.focus();
    }
  }

  function renderExpensesOverview(data) {
    const an = data.analytics || {};
    document.querySelectorAll(".ledger-vault-opt").forEach((el) => {
      el.hidden = !data.debug_mode;
    });
    if (data.receipt_ocr_config) {
      const engEl = $("#exp-receipt-ocr-engine");
      if (engEl && data.receipt_ocr_config.engine) engEl.value = data.receipt_ocr_config.engine;
      const vEl = $("#exp-receipt-vault-local");
      if (vEl && typeof data.receipt_ocr_config.vault_local_only === "boolean") vEl.checked = data.receipt_ocr_config.vault_local_only;
    }

    const periodLabel = _fmtPeriodLabel(an.period_label || an.month || "");
    const prevLbl = _fmtPeriodLabel(an.prev_period_label || an.prev_month || "");
    const momPct = an.mom_delta_pct;
    const momBadge =
      momPct === null || momPct === undefined || !prevLbl
        ? `<span class="muted-note">Wpisów: ${an.expenses_count ?? 0}</span>`
        : `<span class="pill ${momPct > 10 ? "pill-warn" : momPct < 0 ? "pill-ok" : "pill-muted"}" style="font-size:11px;padding:1px 6px">${momPct > 0 ? "▲ +" : momPct < 0 ? "▼ " : ""}${momPct}% vs ${esc(prevLbl)}</span> • ${an.expenses_count ?? 0} poz.`;

    const oneTimeCnt = Number(an.one_time_bills_active_count || 0);
    const varSub =
      (an.variable_recurring_count || 0) > 0
        ? `Stałe: ${an.fixed_recurring_count ?? 0} • Zmienne: ${an.variable_recurring_count} (~${fmtPln(an.estimated_variable_monthly_pln || 0)}/mies.)${oneTimeCnt ? ` • 1× zapl.: ${oneTimeCnt}` : ""}`
        : `Aktywnych cyklicznych: ${an.recurring_active_count ?? 0}${oneTimeCnt ? ` • 1× zapl.: ${oneTimeCnt}` : ""}`;
    const vehPln = Number(an.vehicles_pln || 0);
    const mediaPln = Number(an.media_pln || 0);
    const mediaBr = an.media_breakdown || {};
    const mediaBits = [];
    if (Number(mediaBr.electricity || 0) !== 0) mediaBits.push(`⚡ ${fmtPln(mediaBr.electricity)}`);
    if (Number(mediaBr.gas || 0) !== 0) mediaBits.push(`🔥 ${fmtPln(mediaBr.gas)}`);
    if (Number(mediaBr.water || 0) !== 0) mediaBits.push(`💧 ${fmtPln(mediaBr.water)}`);
    const mediaSub = mediaBits.length
      ? mediaBits.join(" • ")
      : "Prąd, woda, gaz w wybranym okresie";
    const purchPln = an.purchases_pln != null ? an.purchases_pln : an.one_off_pln;
    const billsPln = an.bills_pln != null ? an.bills_pln : an.recurring_actual_pln;

    const kpi = $("#exp-kpi-cards");
    if (kpi) {
      kpi.innerHTML = `
        <div class="kpi-card">
          <div class="kpi-title">💰 Razem (${esc(periodLabel)})</div>
          <div class="kpi-value">${fmtPln(an.total_pln)}</div>
          <div class="kpi-sub">${momBadge}</div>
        </div>
        <div class="kpi-card kpi-card-media" id="exp-kpi-media-card" role="button" tabindex="0" onclick="switchTab('expenses','utilities')" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();switchTab('expenses','utilities');}" title="Kliknij, aby otworzyć Analizę mediów (prąd, woda, gaz)">
          <div class="kpi-title">⚡ Media (prąd, woda, gaz)</div>
          <div class="kpi-value">${fmtPln(mediaPln)}</div>
          <div class="kpi-sub">${mediaSub}</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-title">🛒 Zakupy i wydatki</div>
          <div class="kpi-value">${fmtPln(purchPln)}</div>
          <div class="kpi-sub">Dokumentów / paragonów: <strong>${an.receipts_count ?? 0}</strong>${vehPln > 0 ? ` • 🚗 Pojazdy: <strong>${fmtPln(vehPln)}</strong>` : ""}</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-title">🧾 Opłaty zaksięgowane</div>
          <div class="kpi-value">${fmtPln(billsPln)}</div>
          <div class="kpi-sub">Cykliczne i jednorazowe (bez mediów)</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-title">📅 Stałe opłaty / mies.</div>
          <div class="kpi-value">${fmtPln(an.recurring_monthly_commitment_pln)}</div>
          <div class="kpi-sub">${varSub}</div>
        </div>
      `;
    }

    const catBox = $("#exp-categories-bars");
    if (catBox) {
      const cats = an.by_category || [];
      if (!cats.length) {
        catBox.innerHTML = `<div class="muted-note">Brak wydatków w wybranym okresie (${esc(periodLabel)}).</div>`;
      } else {
        catBox.innerHTML = cats
          .map(
            (c) => `<div style="margin-bottom:8px">
              <div style="display:flex;justify-content:space-between;font-size:13px">
                <span><strong>${esc(c.category)}</strong> <span class="muted-note">(${c.count})</span></span>
                <span><strong>${fmtPln(c.amount)}</strong> <span class="muted-note">(${c.pct}%)</span></span>
              </div>
              <div style="height:7px;background:rgba(148,163,184,.18);border-radius:4px;overflow:hidden;margin-top:3px">
                <div style="height:100%;width:${Math.max(2, Math.min(100, c.pct))}%;background:var(--accent);border-radius:4px"></div>
              </div>
            </div>`
          )
          .join("");
      }
    }

    const benBox = $("#exp-beneficiaries-bars");
    if (benBox) {
      const bens = an.by_beneficiary || [];
      if (!bens.length) {
        benBox.innerHTML = `<div class="muted-note">Brak danych w wybranym okresie.</div>`;
      } else {
        benBox.innerHTML = bens
          .map(
            (b) => `<div style="margin-bottom:7px">
              <div style="display:flex;justify-content:space-between;font-size:13px">
                <span><strong>${esc(benLbl(b.beneficiary, b.label))}</strong> <span class="muted-note">(${b.count})</span></span>
                <span><strong>${fmtPln(b.amount)}</strong> <span class="muted-note">(${b.pct}%)</span></span>
              </div>
              <div style="height:6px;background:rgba(148,163,184,.18);border-radius:4px;overflow:hidden;margin-top:3px">
                <div style="height:100%;width:${Math.max(2, Math.min(100, b.pct))}%;background:#a78bfa;border-radius:4px"></div>
              </div>
            </div>`
          )
          .join("");
      }
    }

    const payerBox = $("#exp-payers-box");
    if (payerBox) {
      const payers = an.by_payer || [];
      payerBox.innerHTML = payers.length
        ? payers
            .map((p) => `<span class="pill pill-blue">👤 ${esc(payerLbl(p.paid_by))}: <strong>${fmtPln(p.amount)}</strong></span>`)
            .join("")
        : `<span class="muted-note">Brak danych płatników w wybranym okresie.</span>`;
    }

    const settleBox = $("#exp-settlement-box");
    if (settleBox) {
      const st = an.settlement || {};
      const sharedTot = Number(st.shared_total_pln || 0);
      const tAmt = Number(st.transfer_amount_pln || 0);
      const hh = window.AlfredHousehold;
      const childPart = (hh?.children?.() || []).map((c) => c.display_name).join(" + ");
      const sharedLabel = childPart ? `Wspólne + Dom + ${childPart}` : "Wspólne + Dom";
      if (sharedTot <= 0 && tAmt <= 0) {
        settleBox.innerHTML = `<div class="muted-note" style="font-size:12px">Brak wspólnych wydatków (${esc(sharedLabel)}) do rozliczenia w wybranym okresie.</div>`;
      } else {
        const breakdown = Array.isArray(st.payers_breakdown) && st.payers_breakdown.length
          ? st.payers_breakdown.map((pb) => `${esc(pb.label || payerLbl(pb.id || pb.payer_id))}: ${fmtPln(pb.amount_pln ?? pb.paid_pln ?? 0)}`).join(", ")
          : (hh?.adults?.() || []).map((m) => `${esc(m.display_name)}: ${fmtPln((st.shared_paid_by_payer || {})[m.id] ?? st[`shared_paid_${m.id}_pln`] ?? 0)}`).join(", ");
        const transfers = Array.isArray(st.transfers) && st.transfers.length
          ? st.transfers
          : (tAmt > 0 && st.transfer_from && st.transfer_to ? [{ from: st.transfer_from, to: st.transfer_to, amount_pln: tAmt }] : []);
        const balanceLine = transfers.length
          ? `<div class="mt-4"><strong>Wyrównanie:</strong> ${transfers.map((tr) => `<span class="pill pill-warn">${esc(payerLbl(tr.from))} → ${esc(payerLbl(tr.to))}: <strong>${fmtPln(tr.amount_pln)}</strong></span>`).join(" ")}</div>`
          : `<div class="mt-4"><span class="pill pill-ok">✅ Wspólne wydatki rozliczone po równo</span></div>`;
        settleBox.innerHTML = `<div class="alert alert-info" style="margin:0;padding:10px 12px;font-size:12.5px">
          <div>${esc(sharedLabel)}: <strong>${fmtPln(sharedTot)}</strong> (${breakdown})</div>
          ${balanceLine}
        </div>`;
      }
    }

    const merchBox = $("#exp-merchants-box");
    if (merchBox) {
      const merchs = an.top_merchants || [];
      merchBox.innerHTML = merchs.length
        ? merchs
            .map(
              (m) => `<div class="kv-row">
                <span>🏪 <strong>${esc(m.merchant)}</strong> <span class="muted-note">(${m.count}×)</span></span>
                <span><strong>${fmtPln(m.amount)}</strong></span>
              </div>`
            )
            .join("")
        : `<div class="muted-note">Brak sklepów / odbiorców w wybranym okresie.</div>`;
    }

    renderExpensesTrendChart(an);

    const upBox = $("#exp-upcoming-list");
    if (upBox) {
      const ups = an.upcoming_14d || [];
      if (!ups.length) {
        upBox.innerHTML = `<div class="muted-note">Brak stałych ani zmiennych płatności w najbliższych 14 dniach.</div>`;
      } else {
        upBox.innerHTML = ups
          .map((u) => {
            const dLbl = u.days_until === 0 ? "dzisiaj" : u.days_until === 1 ? "jutro" : u.days_until < 0 ? `${Math.abs(u.days_until)} dni po terminie` : `za ${u.days_until} dni`;
            const amtHtml = u.is_variable_amount
              ? `<span class="pill pill-warn" style="font-size:11px">〰️ Zmienna${u.last_actual_amount ? ` (ost. ${fmtPln(u.last_actual_amount, u.currency)})` : ""}</span>`
              : `<strong>${fmtPln(u.amount, u.currency)}</strong>`;
            return `<div class="kv-row">
              <span><strong>${esc(u.title)}</strong> <span class="pill ${u.days_until <= 2 ? "pill-warn" : "pill-muted"}">${esc(fmtDateOnly(u.next_due_date))} (${esc(dLbl)})</span></span>
              <span>${amtHtml} <button type="button" class="btn btn-secondary btn-sm" data-rec-log-now="${u.recurring_id}" style="margin-left:6px">💸 Zaksięguj</button></span>
            </div>`;
          })
          .join("");
      }
    }

    if (Array.isArray(an.purchase_categories) && an.purchase_categories.length) {
      purchaseCategoriesCatalog = an.purchase_categories;
    }
    renderExpensesBasketSection(an.items_analytics || null, periodLabel);
  }

  function _basketSrcGroup(it) {
    const src = String(it.classification_source || "");
    if (it.manual_category || src === "manual_item" || src === "learned_manual") return "manual";
    if (src === "learned_gemini") return "gemini";
    if (src === "ml_e5_ngram" || src === "ml_local") return "ml";
    if (src === "rule") return "rule";
    return "fallback";
  }

  function _mfMatch(actual, filter, opts) {
    if (window.AlfredListKit?.matchesMultiFilter) {
      return window.AlfredListKit.matchesMultiFilter(actual, filter, opts);
    }
    const f = String(filter ?? "").trim().toLowerCase();
    if (!f || f === "all") return true;
    const a = String(actual ?? "").trim().toLowerCase();
    return opts?.includes ? a.includes(f) : a === f;
  }

  function _basketItemRowHtml(it, cat, contextKey) {
    const metaParts = [];
    if (it.quantity_display) metaParts.push(it.quantity_display);
    if (it.merchant) metaParts.push(it.merchant);
    if (it.expense_date) metaParts.push(fmtDateOnly(it.expense_date));
    const src = String(it.classification_source || "");
    const srcGrp = _basketSrcGroup(it);
    let srcBadge = "";
    if (it.manual_category || src === "manual_item") {
      srcBadge = ' <span class="pill pill-blue" style="font-size:10px;padding:0 5px" title="Ręcznie przypisana kategoria tej pozycji">📌 ręcznie</span>';
    } else if (src === "learned_manual") {
      srcBadge = ' <span class="pill pill-blue" style="font-size:10px;padding:0 5px" title="Wyuczone z Twojej ręcznej korekty">📌 wzorzec</span>';
    } else if (src === "learned_gemini") {
      srcBadge = ' <span class="pill pill-purple" style="font-size:10px;padding:0 5px" title="Wyuczone paczkowo z Gemini (zapisane lokalnie)">✨ Gemini</span>';
    } else if (src === "ml_e5_ngram" || src === "ml_local") {
      const pct = Math.round(Number(it.classification_confidence || 0) * 100);
      srcBadge = ` <span class="pill pill-ok" style="font-size:10px;padding:0 5px" title="Sklasyfikowane lokalnym modelem ML (${esc(src)}) bez zapytań Gemini">🤖 ML ${pct}%</span>`;
    }
    const hay = `${it.name || ""} ${it.merchant || ""} ${it.expense_date || ""} ${it.expense_date ? fmtDateOnly(it.expense_date) : ""} ${cat.label || ""}`.toLowerCase();
    const itemKey = `${it.expense_id}:${it.item_index}`;
    return `<div class="basket-item-line uni-card-item" data-basket-hay="${esc(hay)}" data-basket-src="${esc(srcGrp)}" data-basket-cat="${esc(cat.id)}">
      <input type="checkbox" class="basket-item-chk" value="${esc(itemKey)}" data-exp-id="${it.expense_id}" data-item-idx="${it.item_index}" data-basket-ctx="${esc(contextKey)}" data-basket-cat="${esc(cat.id)}" style="width:15px;height:15px;flex-shrink:0;margin-right:6px" title="Zaznacz do masowej zmiany kategorii (Shift+klik zaznacza zakres)" />
      <div style="min-width:0;flex:1">
        <div style="font-weight:600;word-break:break-word">${esc(it.name)}${srcBadge}</div>
        <div class="muted-note" style="font-size:11px">${esc(metaParts.join(" • "))}</div>
      </div>
      <div style="display:flex;align-items:center;gap:6px;flex-shrink:0">
        <select class="select-sm basket-item-cat-sel" data-recat-exp="${it.expense_id}" data-recat-idx="${it.item_index}" data-recat-ctx="${esc(contextKey)}" title="Zmień kategorię tej pozycji">
          ${purchaseCatOptionsHtml(cat.id, true)}
        </select>
        <strong style="white-space:nowrap;min-width:62px;text-align:right">${fmtPln(it.amount_pln)}</strong>
      </div>
    </div>`;
  }

  function renderBasketCategoryCardHtml(cat, contextKey) {
    return `<details class="basket-cat-details" data-basket-cat-card="${esc(cat.id)}" data-basket-ctx="${esc(contextKey)}">
      <summary>
        <div class="basket-cat-head">
          <span><strong>${cat.icon} ${esc(cat.label)}</strong> <span class="muted-note">(${cat.items_count} poz. • ${cat.receipts_count} par.)</span></span>
          <span><strong>${fmtPln(cat.amount_pln)}</strong> <span class="muted-note">(${cat.pct}%)</span></span>
        </div>
        <div class="basket-cat-bar-bg">
          <div class="basket-cat-bar-fill" style="width:${Math.max(2, Math.min(100, Number(cat.pct || 0)))}%;background:${esc(cat.color || "#38bdf8")}"></div>
        </div>
      </summary>
      <div class="basket-items-list" data-basket-lazy-list="${esc(cat.id)}" data-basket-ctx="${esc(contextKey)}">
        <div class="muted-note" style="padding:4px 0">Kliknij, aby rozwinąć pozycje…</div>
      </div>
    </details>`;
  }

  function hydrateBasketCategoryList(det, containerEl, contextKey, opts = {}) {
    if (!det || !containerEl) return;
    const catId = det.dataset.basketCatCard || "";
    const cat = containerEl._basketCatMap?.get(catId);
    const listBox = det.querySelector(".basket-items-list");
    if (!cat || !listBox) return;

    const q = (opts.q !== undefined ? opts.q : (containerEl.querySelector(`.basket-items-filter-q[data-basket-ctx="${contextKey}"]`)?.value || "")).trim().toLowerCase();
    const src = opts.src !== undefined ? opts.src : (containerEl.querySelector(`.basket-items-filter-src[data-basket-ctx="${contextKey}"]`)?.value || "");
    const allItems = Array.isArray(cat.top_items) ? cat.top_items : [];
    const matched = allItems.filter((it) => {
      if (q) {
        const hay = `${it.name || ""} ${it.merchant || ""} ${it.expense_date || ""} ${it.expense_date ? fmtDateOnly(it.expense_date) : ""} ${cat.label || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      if (src && !_mfMatch(_basketSrcGroup(it), src)) return false;
      return true;
    });

    const pageSize = 25;
    const limit = opts.limit != null ? Number(opts.limit) : Number(listBox.dataset.lazyLimit || pageSize);
    listBox.dataset.lazyLimit = String(limit);
    listBox.dataset.lazyFilterSig = `${q}||${src}`;

    if (!matched.length) {
      listBox.innerHTML = '<div class="muted-note">Brak pozycji spełniających filtr.</div>';
      return;
    }

    const slice = matched.slice(0, limit);
    const remaining = Math.max(0, matched.length - slice.length);
    const selAllHdr = `<div style="display:flex;justify-content:space-between;align-items:center;padding:4px 0 6px;border-bottom:1px solid var(--border);margin-bottom:4px;font-size:11.5px">
      <label style="display:inline-flex;align-items:center;gap:6px;cursor:pointer;margin:0">
        <input type="checkbox" class="basket-cat-selall" data-basket-ctx="${esc(contextKey)}" data-basket-cat="${esc(cat.id)}" />
        <span>Zaznacz widoczne w tej kategorii (${slice.length}${remaining > 0 ? ` z ${matched.length}` : ""})</span>
      </label>
      <span class="muted-note">Shift+klik zaznacza zakres</span>
    </div>`;
    const footerHtml = remaining > 0
      ? `<div class="uni-lazy-footer basket-lazy-footer" data-basket-ctx="${esc(contextKey)}" data-basket-cat="${esc(cat.id)}">
          <span class="muted-note">Wyświetlono ${slice.length} z ${matched.length} pozycji</span>
          <div class="btn-row" style="gap:6px">
            <button type="button" class="btn btn-secondary btn-xs basket-lazy-more" data-basket-ctx="${esc(contextKey)}" data-basket-cat="${esc(cat.id)}">⬇ Załaduj kolejne ${Math.min(pageSize, remaining)}</button>
            <button type="button" class="btn btn-ghost btn-xs basket-lazy-all" data-basket-ctx="${esc(contextKey)}" data-basket-cat="${esc(cat.id)}">Pokaż wszystkie (${matched.length})</button>
          </div>
        </div>`
      : "";
    listBox.innerHTML = selAllHdr + slice.map((it) => _basketItemRowHtml(it, cat, contextKey)).join("") + footerHtml;
    const lazyFoot = listBox.querySelector(".basket-lazy-footer");
    if (lazyFoot && window.AlfredListKit?.observeLoadMore) {
      window.AlfredListKit.observeLoadMore(lazyFoot, () => {
        hydrateBasketCategoryList(det, containerEl, contextKey, { limit: limit + pageSize, q, src });
      }, { rootMargin: "180px 0px" });
    }
    syncBasketBulkBar(containerEl, contextKey);
  }

  function filterBasketAnalyticsClient(rawAn, groupFilter, merchantFilter) {
    if (!rawAn) return null;
    const gfRaw = (groupFilter || "all").toLowerCase();
    const mfRaw = (merchantFilter || "").trim();
    const hasGf = gfRaw && gfRaw !== "all";
    const hasMf = window.AlfredListKit?.splitMultiFilter ? window.AlfredListKit.splitMultiFilter(mfRaw).length > 0 : Boolean(mfRaw);
    if (!hasGf && !hasMf) return rawAn;
    let foodPln = 0;
    let nonFoodPln = 0;
    let foodCnt = 0;
    let nonFoodCnt = 0;
    const catsOut = [];
    let totalPln = 0;
    let totalCnt = 0;
    const recIds = new Set();

    for (const c of rawAn.by_category || []) {
      const filteredItems = (c.top_items || []).filter((it) => !hasMf || _mfMatch(it.merchant || "", mfRaw, { includes: true }));
      if (!filteredItems.length) continue;
      const amt = Math.round(filteredItems.reduce((acc, x) => acc + Number(x.amount_pln || 0), 0) * 100) / 100;
      const cnt = filteredItems.length;
      if (c.group === "food") {
        foodPln = Math.round((foodPln + amt) * 100) / 100;
        foodCnt += cnt;
      } else {
        nonFoodPln = Math.round((nonFoodPln + amt) * 100) / 100;
        nonFoodCnt += cnt;
      }
      if (hasGf && !_mfMatch(c.group || "", gfRaw)) continue;
      totalPln = Math.round((totalPln + amt) * 100) / 100;
      totalCnt += cnt;
      const cRecs = new Set(filteredItems.map((x) => x.expense_id));
      cRecs.forEach((id) => recIds.add(id));
      catsOut.push({
        ...c,
        amount_pln: amt,
        items_count: cnt,
        receipts_count: cRecs.size,
        top_items: filteredItems,
      });
    }
    catsOut.sort((a, b) => b.amount_pln - a.amount_pln || b.items_count - a.items_count);
    for (const c of catsOut) {
      c.pct = totalPln > 0 ? Math.round((c.amount_pln / totalPln) * 1000) / 10 : 0;
    }
    const grand = Math.round((foodPln + nonFoodPln) * 100) / 100;
    return {
      ...rawAn,
      summary: {
        ...(rawAn.summary || {}),
        total_items_pln: totalPln,
        grand_items_pln: grand,
        items_count: totalCnt,
        receipts_matched: recIds.size,
        food_pln: foodPln,
        food_pct: grand > 0 ? Math.round((foodPln / grand) * 1000) / 10 : 0,
        food_items_count: foodCnt,
        non_food_pln: nonFoodPln,
        non_food_pct: grand > 0 ? Math.round((nonFoodPln / grand) * 1000) / 10 : 0,
        non_food_items_count: nonFoodCnt,
      },
      by_category: catsOut,
    };
  }

  function renderPurchaseCategoriesAnalytics(containerEl, itemsAn, opts = {}) {
    if (!containerEl) return;
    const periodLabel = opts.periodLabel || "";
    const groupFilter = (opts.groupFilter || "all").toLowerCase();
    const contextKey = opts.contextKey || "expenses";
    const s = itemsAn?.summary || {};
    const cats = Array.isArray(itemsAn?.by_category) ? itemsAn.by_category : [];
    const grand = Number(s.grand_items_pln || 0);

    if (!cats.length && grand <= 0) {
      containerEl.innerHTML = `<div class="muted-note">Brak rozpisanych pozycji paragonowych w wybranym okresie${periodLabel ? ` (${esc(periodLabel)})` : ""}. Wgraj zdjęcie paragonu lub zsynchronizuj e-paragony Lidl / Biedronka, aby zobaczyć podział na warzywa, mięso, nabiał, chemię i zabawki.</div>`;
      return;
    }

    const foodPln = Number(s.food_pln || 0);
    const nonFoodPln = Number(s.non_food_pln || 0);
    const foodPct = Number(s.food_pct || 0);
    const nonFoodPct = Number(s.non_food_pct || 0);
    const noItemsPln = Number(s.expenses_without_items_pln || 0);

    const splitHtml = `<div class="basket-split-wrap">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;font-size:13px">
        <span><strong>🧾 Koszyk z paragonów:</strong> <strong>${fmtPln(grand)}</strong> <span class="muted-note">(${s.receipts_matched ?? s.receipts_with_items ?? 0} par. • ${(s.food_items_count || 0) + (s.non_food_items_count || 0)} poz.)</span></span>
        <div class="btn-row" style="gap:6px;flex-wrap:wrap">
          <span class="pill pill-ok">🍎 Spożywcze: <strong>${fmtPln(foodPln)}</strong> (${foodPct}%)</span>
          <span class="pill pill-purple">🧴 Pozaspożywcze: <strong>${fmtPln(nonFoodPln)}</strong> (${nonFoodPct}%)</span>
        </div>
      </div>
      <div class="basket-split-bar" title="Spożywcze ${foodPct}% vs Pozaspożywcze ${nonFoodPct}%">
        <div class="basket-split-seg" style="width:${foodPct}%;background:#22c55e"></div>
        <div class="basket-split-seg" style="width:${nonFoodPct}%;background:#f472b6"></div>
      </div>
      ${noItemsPln > 0 ? `<div class="muted-note" style="font-size:11.5px">Uwaga: pozostałe wydatki bez rozpisanych pozycji paragonu w tym okresie: ${fmtPln(noItemsPln)}.</div>` : ""}
    </div>`;

    const foodCats = cats.filter((c) => c.group === "food");
    const nonFoodCats = cats.filter((c) => c.group !== "food");

    let bodyHtml = "";
    if (groupFilter === "food") {
      bodyHtml = `<div class="basket-group-col mt-12">
        <div class="basket-group-col-head"><span>🍎 Kategorie spożywcze (${foodCats.length})</span><span>${fmtPln(foodPln)}</span></div>
        ${foodCats.length ? foodCats.map((c) => renderBasketCategoryCardHtml(c, contextKey)).join("") : '<div class="muted-note">Brak pozycji spożywczych w tym filtrze.</div>'}
      </div>`;
    } else if (groupFilter === "non_food") {
      bodyHtml = `<div class="basket-group-col mt-12">
        <div class="basket-group-col-head"><span>🧴 Chemia, zabawki, dom i pozostałe (${nonFoodCats.length})</span><span>${fmtPln(nonFoodPln)}</span></div>
        ${nonFoodCats.length ? nonFoodCats.map((c) => renderBasketCategoryCardHtml(c, contextKey)).join("") : '<div class="muted-note">Brak pozycji pozaspożywczych w tym filtrze.</div>'}
      </div>`;
    } else {
      bodyHtml = `<div class="basket-groups-grid mt-12">
        <div class="basket-group-col">
          <div class="basket-group-col-head"><span>🍎 Spożywcze (${foodCats.length})</span><span>${fmtPln(foodPln)} (${foodPct}%)</span></div>
          ${foodCats.length ? foodCats.map((c) => renderBasketCategoryCardHtml(c, contextKey)).join("") : '<div class="muted-note">Brak pozycji spożywczych.</div>'}
        </div>
        <div class="basket-group-col">
          <div class="basket-group-col-head"><span>🧴 Pozaspożywcze — chemia, zabawki, dom (${nonFoodCats.length})</span><span>${fmtPln(nonFoodPln)} (${nonFoodPct}%)</span></div>
          ${nonFoodCats.length ? nonFoodCats.map((c) => renderBasketCategoryCardHtml(c, contextKey)).join("") : '<div class="muted-note">Brak pozycji pozaspożywczych.</div>'}
        </div>
      </div>`;
    }
    const filterAndBulkHtml = `<div class="btn-row mt-10" style="flex-wrap:wrap;gap:6px;align-items:center" data-basket-filter-bar="${esc(contextKey)}">
      <input type="text" class="input-sm basket-items-filter-q" data-basket-ctx="${esc(contextKey)}" placeholder="🔎 Filtruj pozycje paragonowe (nazwa produktu, sklep, data)…" style="min-width:210px;flex:1" />
      <select class="select-sm basket-items-filter-src" data-basket-ctx="${esc(contextKey)}" title="Filtruj po źródle klasyfikacji">
        <option value="">Wszystkie źródła</option>
        <option value="manual">📌 Ręczne / wzorce</option>
        <option value="gemini">✨ Wyuczone z Gemini</option>
        <option value="ml">🤖 Lokalny ML</option>
        <option value="rule">📏 Reguła słownikowa</option>
        <option value="fallback">📦 Inne / bez reguły</option>
      </select>
      <button type="button" class="btn btn-primary btn-xs basket-items-filter-apply" data-basket-ctx="${esc(contextKey)}">🔎 Szukaj</button>
      <span class="pill pill-muted basket-items-filter-count" data-basket-ctx="${esc(contextKey)}">Rozwiń kategorię lub wpisz frazę</span>
    </div>
    <div class="uni-bulk-bar hidden mt-8" data-basket-bulk-bar="${esc(contextKey)}">
      <div class="uni-bulk-left">
        <span class="uni-bulk-count" data-basket-bulk-count="${esc(contextKey)}">Zaznaczono: <strong>0</strong></span>
      </div>
      <div class="uni-bulk-actions">
        <select class="select-sm uni-target-select basket-bulk-cat-sel" data-basket-ctx="${esc(contextKey)}" title="Docelowa kategoria dla zaznaczonych pozycji">
          <option value="">Wybierz kategorię…</option>
          ${purchaseCatOptionsHtml("", false)}
        </select>
        <button type="button" class="btn btn-primary btn-xs basket-bulk-apply" data-basket-ctx="${esc(contextKey)}">📌 Zmień kategorię zaznaczonym</button>
        <button type="button" class="btn btn-secondary btn-xs basket-bulk-auto" data-basket-ctx="${esc(contextKey)}">🤖 Przywróć Auto</button>
        <button type="button" class="btn btn-ghost btn-xs basket-bulk-clear" data-basket-ctx="${esc(contextKey)}">Odznacz</button>
      </div>
    </div>`;

    containerEl._basketCatMap = new Map(cats.map((c) => [c.id, c]));
    containerEl.innerHTML = splitHtml + filterAndBulkHtml + bodyHtml;
    const srcSel = containerEl.querySelector(`.basket-items-filter-src[data-basket-ctx="${contextKey}"]`);
    if (srcSel && window.AlfredListKit?.enhanceMultiFilter) {
      window.AlfredListKit.enhanceMultiFilter(srcSel, { allLabel: "Wszystkie źródła", allValue: "" });
    }
    if (window.AlfredListKit?.wireShiftSelect) {
      window.AlfredListKit.wireShiftSelect(containerEl, ".basket-item-chk", () => syncBasketBulkBar(containerEl, contextKey));
    }
  }

  function syncBasketBulkBar(containerEl, contextKey) {
    if (!containerEl) return;
    const bar = containerEl.querySelector(`[data-basket-bulk-bar="${contextKey}"]`);
    if (!bar) return;
    const checked = Array.from(containerEl.querySelectorAll(`.basket-item-chk[data-basket-ctx="${contextKey}"]:checked`));
    const n = checked.length;
    bar.classList.toggle("hidden", n === 0);
    const cnt = bar.querySelector(`[data-basket-bulk-count="${contextKey}"]`);
    if (cnt) cnt.innerHTML = `Zaznaczono: <strong>${n}</strong>`;
    containerEl.querySelectorAll(`.basket-cat-selall[data-basket-ctx="${contextKey}"]`).forEach((selAll) => {
      const cat = selAll.dataset.basketCat;
      const box = selAll.closest(".basket-items-list");
      if (!box) return;
      const vis = Array.from(box.querySelectorAll(`.basket-item-chk[data-basket-cat="${cat}"]`)).filter(
        (c) => !c.closest(".basket-item-line")?.classList.contains("uni-row-hidden")
      );
      const visOn = vis.filter((c) => c.checked).length;
      selAll.checked = vis.length > 0 && visOn === vis.length;
      selAll.indeterminate = visOn > 0 && visOn < vis.length;
    });
  }

  function applyBasketItemsFilter(containerEl, contextKey) {
    if (!containerEl) return;
    const q = (containerEl.querySelector(`.basket-items-filter-q[data-basket-ctx="${contextKey}"]`)?.value || "").trim().toLowerCase();
    const src = containerEl.querySelector(`.basket-items-filter-src[data-basket-ctx="${contextKey}"]`)?.value || "";
    const active = Boolean(q || src);
    let totalVis = 0;
    let totalAll = 0;
    containerEl.querySelectorAll(".basket-cat-details").forEach((det) => {
      const catId = det.dataset.basketCatCard || "";
      const cat = containerEl._basketCatMap?.get(catId);
      const allItems = Array.isArray(cat?.top_items) ? cat.top_items : [];
      totalAll += allItems.length;
      const matchedCnt = allItems.filter((it) => {
        if (q) {
          const hay = `${it.name || ""} ${it.merchant || ""} ${it.expense_date || ""} ${it.expense_date ? fmtDateOnly(it.expense_date) : ""} ${cat?.label || ""}`.toLowerCase();
          if (!hay.includes(q)) return false;
        }
        if (src && !_mfMatch(_basketSrcGroup(it), src)) return false;
        return true;
      }).length;
      totalVis += matchedCnt;
      if (active) {
        det.classList.toggle("uni-row-hidden", matchedCnt === 0);
        if (matchedCnt > 0) {
          det.open = true;
          hydrateBasketCategoryList(det, containerEl, contextKey, { limit: 25, q, src });
        }
      } else {
        det.classList.remove("uni-row-hidden");
        if (det.open) {
          hydrateBasketCategoryList(det, containerEl, contextKey, { limit: 25, q: "", src: "" });
        }
      }
    });
    const pill = containerEl.querySelector(`.basket-items-filter-count[data-basket-ctx="${contextKey}"]`);
    if (pill) {
      pill.textContent = active ? `Dopasowano: ${totalVis} / ${totalAll} poz.` : `${totalAll} poz. (kliknij kategorię, aby rozwinąć)`;
      pill.className = `pill ${active ? (totalVis > 0 ? "pill-blue" : "pill-warn") : "pill-muted"} basket-items-filter-count`;
    }
    syncBasketBulkBar(containerEl, contextKey);
  }

  function populateMerchantFilterSelect(selEl, merchants) {
    if (!selEl) return;
    const prev = selEl.value || "";
    const list = Array.isArray(merchants) ? merchants : [];
    const sig = list.map((m) => `${m.merchant}:${m.receipts}`).join("|");
    if (selEl.dataset.merchSig === sig && selEl.options.length > 0) return;
    selEl.dataset.merchSig = sig;
    selEl.innerHTML =
      `<option value="">🏪 Wszystkie sklepy (${list.length})</option>` +
      list
        .map((m) => `<option value="${esc(m.merchant)}">${esc(m.merchant)} (${m.receipts} par. • ${fmtPln(m.amount_pln)})</option>`)
        .join("");
    if (prev) {
      const tokens = window.AlfredListKit?.splitMultiFilter ? window.AlfredListKit.splitMultiFilter(prev) : [prev];
      const valid = tokens.filter((t) => list.some((m) => m.merchant === t));
      if (valid.length === 1) {
        selEl.value = valid[0];
      } else if (valid.length > 1) {
        const syn = document.createElement("option");
        syn.value = valid.join(",");
        syn.textContent = `${valid.length} wybrane`;
        syn.hidden = true;
        syn.dataset.mfSynthetic = "1";
        selEl.appendChild(syn);
        selEl.value = syn.value;
      }
    }
    if (window.AlfredListKit?.syncMultiFilter) window.AlfredListKit.syncMultiFilter(selEl);
  }

  function renderExpensesBasketSection(rawItemsAn, periodLabel = "") {
    const box = $("#exp-basket-analytics-box");
    if (!box) return;
    populateMerchantFilterSelect($("#exp-basket-merchant"), rawItemsAn?.merchants || []);
    const gf = $("#exp-basket-group")?.value || "all";
    const mf = $("#exp-basket-merchant")?.value || "";
    const filtered = filterBasketAnalyticsClient(rawItemsAn, gf, mf);
    renderPurchaseCategoriesAnalytics(box, filtered, {
      periodLabel,
      groupFilter: gf,
      contextKey: "expenses",
    });
  }

  function applyShoppingAnalyticsPreset(preset) {
    shoppingAnalyticsState.preset = preset;
    const now = new Date();
    const pad2 = (n) => String(n).padStart(2, "0");
    const fmtD = (d) => `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
    if (preset === "all") {
      shoppingAnalyticsState.period_mode = "all";
      shoppingAnalyticsState.month = "";
      shoppingAnalyticsState.year = "";
      shoppingAnalyticsState.date_from = "";
      shoppingAnalyticsState.date_to = "";
    } else if (preset === "cur_month") {
      shoppingAnalyticsState.period_mode = "month";
      shoppingAnalyticsState.month = `${now.getFullYear()}-${pad2(now.getMonth() + 1)}`;
      shoppingAnalyticsState.date_from = "";
      shoppingAnalyticsState.date_to = "";
    } else if (preset === "prev_month") {
      const prev = new Date(now.getFullYear(), now.getMonth() - 1, 1);
      shoppingAnalyticsState.period_mode = "month";
      shoppingAnalyticsState.month = `${prev.getFullYear()}-${pad2(prev.getMonth() + 1)}`;
      shoppingAnalyticsState.date_from = "";
      shoppingAnalyticsState.date_to = "";
    } else {
      const daysMap = { last_30d: 30, last_90d: 90, last_180d: 180, last_365d: 365 };
      const dCount = daysMap[preset] || 90;
      const start = new Date(now.getFullYear(), now.getMonth(), now.getDate() - (dCount - 1));
      shoppingAnalyticsState.period_mode = "range";
      shoppingAnalyticsState.month = "";
      shoppingAnalyticsState.date_from = fmtD(start);
      shoppingAnalyticsState.date_to = fmtD(now);
    }
    if ($("#shop-an-date-from")) $("#shop-an-date-from").value = shoppingAnalyticsState.date_from;
    if ($("#shop-an-date-to")) $("#shop-an-date-to").value = shoppingAnalyticsState.date_to;
    document.querySelectorAll("[data-shop-an-preset]").forEach((b) => {
      const act = b.dataset.shopAnPreset === preset;
      b.classList.toggle("btn-primary", act);
      b.classList.toggle("btn-secondary", !act);
    });
  }

  async function loadShoppingAnalyticsPanel() {
    const box = $("#shop-an-content");
    if (!box) return;
    const qs = new URLSearchParams();
    qs.set("period_mode", shoppingAnalyticsState.period_mode || "all");
    if (shoppingAnalyticsState.month) qs.set("month", shoppingAnalyticsState.month);
    if (shoppingAnalyticsState.date_from) qs.set("date_from", shoppingAnalyticsState.date_from);
    if (shoppingAnalyticsState.date_to) qs.set("date_to", shoppingAnalyticsState.date_to);
    const group = $("#shop-an-group")?.value || "all";
    const merchant = $("#shop-an-merchant")?.value || "";
    const scope = $("#shop-an-scope")?.value || "";
    qs.set("group", group);
    if (merchant) qs.set("merchant", merchant);
    if (scope) qs.set("scope", scope);
    try {
      const data = await apiJson(`/api/shopping/analytics?${qs.toString()}`);
      shoppingAnalyticsCache = data;
      document.querySelectorAll(".ledger-vault-opt").forEach((el) => {
        el.hidden = !data.debug_mode;
      });
      if (Array.isArray(data.purchase_categories) && data.purchase_categories.length) {
        purchaseCategoriesCatalog = data.purchase_categories;
      }
      populateMerchantFilterSelect($("#shop-an-merchant"), data.items_analytics?.merchants || []);
      const metaEl = $("#shop-an-period-meta");
      if (metaEl) {
        const s = data.items_analytics?.summary || {};
        metaEl.innerHTML = `Okres: <strong>${esc(data.period_label || "Cała historia")}</strong> • Przeanalizowano <strong>${s.receipts_matched ?? s.receipts_with_items ?? 0}</strong> paragonów (${s.items_count ?? 0} pozycji)${merchant ? ` • Sklep: <strong>${esc(merchant)}</strong>` : ""}`;
      }
      renderPurchaseCategoriesAnalytics(box, data.items_analytics, {
        periodLabel: data.period_label || "",
        groupFilter: group,
        contextKey: "shopping",
      });
      loadProductClassifierPanel();
    } catch (err) {
      box.innerHTML = `<div class="alert alert-err">Błąd ładowania analizy zakupów: ${esc(err.message)}</div>`;
    }
  }

  let prodClfStatusCache = null;

  function renderProductClassifierEstimate() {
    const estEl = $("#prod-clf-estimate");
    if (!estEl || !prodClfStatusCache) return;
    const q = prodClfStatusCache.queue || {};
    const mode = $("#prod-clf-mode")?.value || "uncertain_and_inne";
    const bs = Math.max(20, Math.min(150, Number($("#prod-clf-batch-size")?.value || 100)));
    const maxB = Math.max(1, Number($("#prod-clf-max-batches")?.value || 10));
    let cnt = 0;
    let modeLbl = "";
    if (mode === "inne_only") {
      cnt = Number(q.inne_only_count || 0);
      modeLbl = "tylko „Inne”";
    } else if (mode === "all_unlearned") {
      cnt = Number(q.all_unlearned_count || 0);
      modeLbl = "wszystkie nieuczone";
    } else {
      cnt = Number(q.uncertain_and_inne_count || 0);
      modeLbl = "niepewne i „Inne”";
    }
    const reqNeeded = cnt > 0 ? Math.ceil(cnt / bs) : 0;
    const reqRun = Math.min(reqNeeded, maxB);
    const prodsRun = Math.min(cnt, reqRun * bs);
    const alNote = $("#prod-clf-active-learning")?.checked && mode !== "all_unlearned"
      ? " (Active Learning może obniżyć liczbę zapytań jeszcze bardziej)"
      : "";
    if (!cnt) {
      estEl.innerHTML = `✅ Brak produktów w kolejce dla trybu <strong>${esc(modeLbl)}</strong> — 0 zapytań Gemini potrzebnych.`;
    } else {
      estEl.innerHTML = `Kolejka (${esc(modeLbl)}): <strong>${cnt}</strong> unikalnych produktów → maks. <strong>${reqRun}</strong> ${reqRun === 1 ? "zapytanie" : reqRun < 5 ? "zapytania" : "zapytań"} Gemini w tym przebiegu (do ${prodsRun} prod., łącznie na całość ~${reqNeeded})${alNote}.`;
    }
  }

  async function loadProductClassifierPanel() {
    const kpiBox = $("#prod-clf-kpis");
    if (!kpiBox) return;
    const bs = Number($("#prod-clf-batch-size")?.value || 100);
    try {
      const st = await apiJson(`/api/shopping/classifier/status?batch_size=${bs}`);
      prodClfStatusCache = st;
      if (Array.isArray(st.categories) && st.categories.length) {
        purchaseCategoriesCatalog = st.categories;
        const catSel = $("#prod-clf-dict-cat");
        if (catSel && catSel.options.length <= 1) {
          catSel.innerHTML =
            '<option value="">Wszystkie kategorie</option>' +
            st.categories.map((c) => `<option value="${esc(c.id)}">${c.icon} ${esc(c.label)}</option>`).join("");
        }
      }
      const m = st.model || {};
      const cov = st.coverage || {};
      const cfg = st.config || {};
      if ($("#prod-clf-auto-teach")) $("#prod-clf-auto-teach").checked = Boolean(cfg.auto_teach_enabled);
      const mlLbl = m.trained
        ? (m.e5_active ? `🤖 ML aktywny (E5 + N-gram)` : `🤖 ML aktywny (N-gram)`)
        : `🤖 ML czeka na przykłady (${m.real_examples || 0}/8)`;
      const cvPill = m.cv_accuracy_pct != null
        ? `<span class="pill pill-ok" title="5-krotna walidacja krzyżowa na wyuczonych produktach (n=${m.cv_samples || 0})">🎯 Dokładność ML (CV): <strong>${m.cv_accuracy_pct}%</strong></span>`
        : "";
      const bySrc = cov.by_source_occurrences || {};
      const mlOcc = Number(bySrc.ml_e5_ngram || 0) + Number(bySrc.ml_local || 0);
      kpiBox.innerHTML = [
        `<span class="pill pill-purple" title="Zapisane w PostgreSQL (przetrwają restart)">📚 Wyuczone wzorce: <strong>${st.learned_total || 0}</strong> (📌 ${st.learned_manual || 0} • ✨ ${st.learned_gemini || 0})</span>`,
        `<span class="pill ${m.trained ? "pill-ok" : "pill-muted"}">${mlLbl}${mlOcc > 0 ? ` • uogólnił ${mlOcc} poz.` : ""}</span>`,
        cvPill,
        `<span class="pill pill-blue">✅ Rozpoznane: <strong>${cov.recognized_pct ?? 0}%</strong> pozycji (${cov.recognized_pln_pct ?? 0}% kwoty)</span>`,
        `<span class="pill ${(cov.inne_occurrences || 0) > 0 ? "pill-warn" : "pill-ok"}">📦 „Inne”: <strong>${cov.inne_unique || 0}</strong> prod. (${cov.inne_occurrences || 0} poz. • ${fmtPln(cov.inne_pln || 0)})</span>`,
        !st.gemini_ready ? `<span class="pill pill-err">⚠️ Brak GEMINI_API_KEY</span>` : "",
      ]
        .filter(Boolean)
        .join("");
      renderProductClassifierEstimate();
      if ($("#prod-clf-dict-details")?.open) {
        loadProductClassifierDictionary();
      }
    } catch (err) {
      kpiBox.innerHTML = `<span class="pill pill-err">Błąd statusu klasyfikatora: ${esc(err.message)}</span>`;
    }
  }

  const PROD_CLF_DICT_PAGE_SIZE = 40;
  const prodClfDictState = { offset: 0, total: 0, loaded: 0, loading: false, bySource: {}, sort: "" };

  function _ensureLazyFooterAfterTable(tbodyEl, footerId) {
    let foot = document.getElementById(footerId);
    if (foot) return foot;
    const wrap = tbodyEl.closest(".table-wrap") || tbodyEl.closest("table");
    if (!wrap || !wrap.parentNode) return null;
    foot = document.createElement("div");
    foot.id = footerId;
    foot.className = "uni-lazy-footer hidden";
    wrap.parentNode.insertBefore(foot, wrap.nextSibling);
    return foot;
  }

  function _prodClfDictRowHtml(it) {
    const srcTag =
      it.source === "manual"
        ? '<span class="pill pill-blue" style="font-size:10px;padding:0 5px">📌 ręczny</span>'
        : `<span class="pill pill-purple" style="font-size:10px;padding:0 5px" title="Model: ${esc(it.model_name || "Gemini")}">✨ Gemini</span>`;
    const upd = it.updated_at ? fmtTime(it.updated_at) : "—";
    return `<tr data-norm-name="${esc(it.norm_name)}" data-raw-name="${esc(it.sample_raw_name || it.norm_name)}" data-updated-at="${esc(it.updated_at || "")}">
      <td>
        <div style="font-weight:600;word-break:break-word">${esc(it.sample_raw_name || it.norm_name)} ${srcTag}</div>
        <div class="muted-note" style="font-size:11px">klucz: <code>${esc(it.norm_name)}</code></div>
      </td>
      <td style="white-space:nowrap">${esc(it.sample_merchant || "—")}</td>
      <td style="white-space:nowrap"><strong>${it.seen_count || 1}×</strong></td>
      <td style="white-space:nowrap;font-size:11.5px">${esc(upd)}</td>
      <td style="white-space:nowrap">
        <div class="btn-row" style="gap:4px">
          <select class="select-sm prod-clf-dict-cat-edit" data-clf-raw="${esc(it.sample_raw_name || it.norm_name)}" data-clf-merch="${esc(it.sample_merchant || "")}" title="Popraw kategorię (uczy lokalny ML)">
            ${purchaseCatOptionsHtml(it.category, false)}
          </select>
          <button type="button" class="btn btn-secondary btn-xs prod-clf-dict-del" data-clf-del="${esc(it.norm_name)}" title="Usuń ten wzorzec ze słownika">🗑️</button>
        </div>
      </td>
    </tr>`;
  }

  async function loadProductClassifierDictionary(opts = {}) {
    const tbody = $("#prod-clf-dict-tbody");
    const metaEl = $("#prod-clf-dict-meta");
    if (!tbody) return;
    const append = !!opts.append;
    if (append && (prodClfDictState.loading || prodClfDictState.loaded >= prodClfDictState.total)) return;
    prodClfDictState.loading = true;
    const reqOffset = append ? prodClfDictState.offset : 0;

    const qs = new URLSearchParams();
    const q = ($("#prod-clf-dict-q")?.value || "").trim();
    const src = $("#prod-clf-dict-src")?.value || "";
    const cat = $("#prod-clf-dict-cat")?.value || "";
    const merch = ($("#prod-clf-dict-merch")?.value || "").trim();
    const dateFrom = ($("#prod-clf-dict-date-from")?.value || "").trim();
    const dateTo = ($("#prod-clf-dict-date-to")?.value || "").trim();
    if (q) qs.set("q", q);
    if (src) qs.set("source", src);
    if (cat) qs.set("category", cat);
    if (merch) qs.set("merchant", merch);
    if (dateFrom) qs.set("date_from", dateFrom);
    if (dateTo) qs.set("date_to", dateTo);
    if (prodClfDictState.sort) qs.set("sort", prodClfDictState.sort);
    qs.set("limit", String(PROD_CLF_DICT_PAGE_SIZE));
    qs.set("offset", String(reqOffset));

    const footer = _ensureLazyFooterAfterTable(tbody, "prod-clf-dict-lazy-footer");
    if (!append) {
      prodClfDictState.offset = 0;
      prodClfDictState.loaded = 0;
      prodClfDictState.total = 0;
      tbody.innerHTML = '<tr><td colspan="5" class="muted-note">Ładowanie słownika wzorców…</td></tr>';
      if (footer) footer.classList.add("hidden");
    }
    try {
      const data = await apiJson(`/api/shopping/classifier/examples?${qs.toString()}`);
      const items = data.items || [];
      prodClfDictState.total = Number(data.total ?? items.length);
      prodClfDictState.bySource = data.by_source || prodClfDictState.bySource;
      if (!append) {
        if (!items.length) {
          tbody.innerHTML = '<tr><td colspan="5" class="muted-note">Brak wyuczonych wzorców spełniających filtr.</td></tr>';
          if (metaEl) metaEl.innerHTML = `Pokazano <strong>0</strong> z <strong>0</strong> wzorców.`;
          if (footer) footer.classList.add("hidden");
          return;
        }
        tbody.innerHTML = items.map(_prodClfDictRowHtml).join("");
        prodClfDictState.loaded = items.length;
        prodClfDictState.offset = items.length;
      } else if (items.length) {
        tbody.insertAdjacentHTML("beforeend", items.map(_prodClfDictRowHtml).join(""));
        prodClfDictState.loaded += items.length;
        prodClfDictState.offset += items.length;
      }
      if (metaEl) {
        metaEl.innerHTML = `Załadowano <strong>${prodClfDictState.loaded}</strong> z <strong>${prodClfDictState.total}</strong> wzorców (📌 ręczne: ${prodClfDictState.bySource?.manual || 0} • ✨ Gemini: ${prodClfDictState.bySource?.gemini || 0}). Przewiń niżej, aby automatycznie doładować kolejne.`;
      }
      if (footer) {
        const rem = Math.max(0, prodClfDictState.total - prodClfDictState.loaded);
        if (rem > 0 && items.length > 0) {
          footer.classList.remove("hidden");
          footer.innerHTML = `<span class="muted-note">Załadowano ${prodClfDictState.loaded} z ${prodClfDictState.total} wzorców (serwerowy lazy loading)</span>
            <button type="button" class="btn btn-secondary btn-xs" id="btn-prod-clf-dict-more">⬇ Załaduj kolejne ${Math.min(PROD_CLF_DICT_PAGE_SIZE, rem)}</button>`;
          $("#btn-prod-clf-dict-more")?.addEventListener("click", () => loadProductClassifierDictionary({ append: true }));
          if (window.AlfredListKit?.observeLoadMore) {
            window.AlfredListKit.observeLoadMore(footer, () => loadProductClassifierDictionary({ append: true }), { rootMargin: "240px 0px" });
          }
        } else {
          footer.classList.add("hidden");
        }
      }
    } catch (err) {
      if (!append) {
        tbody.innerHTML = `<tr><td colspan="5" class="alert alert-err">Błąd ładowania słownika: ${esc(err.message)}</td></tr>`;
      } else {
        showToast(err.message || "Błąd doładowywania słownika", true);
      }
    } finally {
      prodClfDictState.loading = false;
    }
  }

  async function runProductClassifierGeminiTrain() {
    const btn = $("#btn-prod-clf-train-gemini");
    const resBox = $("#prod-clf-result");
    if (!btn) return;
    const mode = $("#prod-clf-mode")?.value || "uncertain_and_inne";
    const batchSize = Number($("#prod-clf-batch-size")?.value || 100);
    const maxBatches = Number($("#prod-clf-max-batches")?.value || 10);
    const activeLearning = Boolean($("#prod-clf-active-learning")?.checked);
    const origTxt = btn.textContent;
    btn.disabled = true;
    btn.textContent = "⏳ Douczanie paczkami…";
    if (resBox) {
      resBox.innerHTML = `<div class="muted-note">⏳ Wysyłam paczki po ${batchSize} unikalnych produktów do Gemini (limit: ${maxBatches} zap.) i trenuję lokalny model ML… Postęp widać też w oknie zadań w tle (⚙️).</div>`;
    }
    try {
      const res = await apiJson("/api/shopping/classifier/train-gemini", {
        method: "POST",
        body: JSON.stringify({
          mode,
          batch_size: batchSize,
          max_batches: maxBatches,
          active_learning: activeLearning,
          apply_to_receipts: true,
        }),
      });
      const cvTxt = res.fit_stats?.cv_accuracy != null ? ` • Dokładność lokalnego ML (CV): <strong>${(res.fit_stats.cv_accuracy * 100).toFixed(1)}%</strong>` : "";
      const errTxt = Array.isArray(res.errors) && res.errors.length ? `<div class="muted-note mt-4">⚠️ Uwagi: ${esc(res.errors.join(" | "))}</div>` : "";
      const remTxt = Number(res.remaining_candidates || 0) > 0 ? ` • Pozostało w kolejce: <strong>${res.remaining_candidates}</strong>` : " • Kolejka pusta ✅";
      if (resBox) {
        resBox.innerHTML = `<div class="alert alert-ok">
          <strong>✅ Zakończono douczanie klasyfikatora!</strong>
          Wysłano zapytań Gemini: <strong>${res.gemini_requests_sent || 0}</strong> (${esc((res.models_used || []).join(", ") || "brak")}) •
          Wyuczono: <strong>${res.products_learned || 0}</strong> produktów •
          Pominięto lokalnie (Active Learning): <strong>${res.skipped_by_active_learning || 0}</strong> •
          „Inne”: <strong>${res.inne_before_occurrences ?? 0} → ${res.inne_after_occurrences ?? 0}</strong> poz. (${fmtPln(res.inne_before_pln || 0)} → ${fmtPln(res.inne_after_pln || 0)})${cvTxt}${remTxt}
          ${errTxt}
        </div>`;
      }
      showToast(`✨ Wyuczono ${res.products_learned || 0} prod. w ${res.gemini_requests_sent || 0} zap. Gemini`);
      await loadShoppingAnalyticsPanel();
    } catch (err) {
      if (resBox) resBox.innerHTML = `<div class="alert alert-err">Błąd douczania Gemini: ${esc(err.message)}</div>`;
      showToast(err.message || "Błąd douczania klasyfikatora", true);
    } finally {
      btn.disabled = false;
      btn.textContent = origTxt;
    }
  }

  async function runProductClassifierLocalReclassify() {
    const btn = $("#btn-prod-clf-reclassify-local");
    const resBox = $("#prod-clf-result");
    if (!btn) return;
    const origTxt = btn.textContent;
    btn.disabled = true;
    btn.textContent = "⏳ Przeliczam lokalnie…";
    if (resBox) {
      resBox.innerHTML = '<div class="muted-note">⏳ Trening lokalnego modelu ML (E5 + N-gram) i przeliczenie wszystkich paragonów (0 zapytań Gemini)…</div>';
    }
    try {
      const res = await apiJson("/api/shopping/classifier/reclassify-local", {
        method: "POST",
        body: JSON.stringify({ warm_e5: true }),
      });
      const cvTxt = res.cv_accuracy != null ? ` • CV ML: <strong>${(res.cv_accuracy * 100).toFixed(1)}%</strong>` : "";
      if (resBox) {
        resBox.innerHTML = `<div class="alert alert-ok">
          <strong>⚡ Przeliczono 100% lokalnie (0 zapytań Gemini)!</strong>
          Przeskanowano <strong>${res.receipts_scanned || 0}</strong> par. (${res.items_scanned || 0} poz.) •
          Zaktualizowano <strong>${res.receipts_updated || 0}</strong> par. (${res.items_updated || 0} poz.) •
          ML uogólnił: <strong>${res.ml_generalized_items || 0}</strong> poz. •
          Pozostało w „Inne”: <strong>${res.inne_after_occurrences ?? 0}</strong> poz.${cvTxt}
        </div>`;
      }
      showToast(`⚡ Przeliczono lokalnie (${res.items_updated || 0} zmian, 0 Gemini)`);
      await loadShoppingAnalyticsPanel();
    } catch (err) {
      if (resBox) resBox.innerHTML = `<div class="alert alert-err">Błąd lokalnego przeliczenia: ${esc(err.message)}</div>`;
      showToast(err.message || "Błąd lokalnego przeliczenia", true);
    } finally {
      btn.disabled = false;
      btn.textContent = origTxt;
    }
  }

  const EXP_SINGLE_CHUNK = 40;
  let expensesSingleRowsCache = [];
  let expensesSingleRenderLimit = EXP_SINGLE_CHUNK;
  let expensesSingleSort = { dataColIndex: -1, dir: "" };

  function _expenseSingleRowHtml(ex, opts = {}) {
    const hasItems = Array.isArray(ex.items) && ex.items.length > 0;
    const isPdf = ex.receipt_asset_uri && /\.pdf(\?.*)?$/i.test(String(ex.receipt_asset_uri));
    const docIco = isPdf ? "📄" : (ex.document_type === "invoice" ? "📄" : ex.document_type === "payment_confirmation" ? "🏦" : "🧾");
    const recBtn = ex.receipt_asset_uri || hasItems
      ? `<button type="button" class="btn btn-secondary btn-sm" data-exp-receipt-id="${ex.expense_id}" data-preview-box="${esc(opts.previewBox || "#exp-receipt-preview")}" title="Podgląd dokumentu / paragonu i pozycji">${docIco}</button>`
      : "";
    const itemsTag = hasItems
      ? ` <button type="button" class="pill pill-blue" data-exp-receipt-id="${ex.expense_id}" data-preview-box="${esc(opts.previewBox || "#exp-receipt-preview")}" style="font-size:10.5px;padding:1px 6px;border:none;cursor:pointer" title="Kliknij, aby zobaczyć pozycje z ilościami i wagą">🧾 ${ex.items.length} poz.</button>`
      : "";
    const docBadge =
      ex.document_type && !["manual", "receipt", "ereceipt", "other"].includes(ex.document_type)
        ? ` <span class="pill pill-blue" style="font-size:10px;padding:1px 5px">${esc(DOC_TYPE_LABELS[ex.document_type] || ex.document_type)}</span>`
        : "";
    const docNumTag = ex.document_number
      ? ` <span class="pill pill-muted" style="font-size:10px;padding:1px 5px">${esc(ex.document_number)}</span>`
      : "";
    const vehTag = ex.vehicle_name
      ? ` <span class="pill pill-warn" style="font-size:10px;padding:1px 5px">${VEH_TYPE_ICONS[ex.vehicle_type] || "🚗"} ${esc(ex.vehicle_name)}</span>`
      : "";
    const secTag =
      opts.showSectionPill && ex.expense_section && ex.expense_section !== "purchases"
        ? ` <span class="pill pill-purple" style="font-size:10px;padding:1px 5px">${esc(SECTION_LABELS[ex.expense_section] || ex.expense_section)}</span>`
        : "";
    const recTag = ex.recurring_id ? ' <span class="pill pill-purple" style="font-size:10px;padding:1px 5px">🔁 cykliczna</span>' : "";
    const l3Tag = ex.l3_fact_id ? ` <span class="pill pill-muted" style="font-size:10px;padding:1px 5px">🧠 L3 #${ex.l3_fact_id}</span>` : "";
    const srcLbl = SOURCE_LABELS[ex.source] || DOC_TYPE_LABELS[ex.document_type] || ex.source || "manual";
    const um = ex.utility_meta && typeof ex.utility_meta === "object" ? ex.utility_meta : null;
    const uRole = String(um?.billing_role || "").toLowerCase();
    const isSemiSettlement = uRole === "settlement" && (um?.billing_cycle === "semi_annual" || um?.settlement_actual_cost_pln != null || ex.source === "eparagon_tauron");
    const isForecastBill = uRole === "forecast" || Boolean(um?.is_forecast);
    const isCreditAmt = Number(ex.amount || 0) < -0.004;
    let roleTag = "";
    if (isSemiSettlement) {
      if (isCreditAmt) {
        roleTag = ' <span class="pill pill-ok" style="font-size:10px;padding:1px 5px" title="Rozliczenie półroczne — nadpłata po prognozach">⚖️ Nadpłata (rozl. 6m)</span>';
      } else {
        roleTag = ' <span class="pill pill-blue" style="font-size:10px;padding:1px 5px" title="Rozliczenie półroczne — wyrównanie rzeczywistego zużycia">⚖️ Wyrównanie (6m)</span>';
      }
    } else if (isForecastBill) {
      const fcIdx = um?.installment_index ? ` ${um.installment_index}${um?.installments_total ? `/${um.installments_total}` : ""}` : "";
      roleTag = ` <span class="pill pill-warn" style="font-size:10px;padding:1px 5px" title="Rata prognozowa przed kolejnym rozliczeniem półrocznym">🔮 Prognoza${esc(fcIdx)}</span>`;
      if (um?.prepaid_in_advance) {
        roleTag += ' <span class="pill pill-ok" style="font-size:10px;padding:1px 5px" title="Prognoza opłacona z góry i automatycznie zaksięgowana">⚡ Opłacona do przodu</span>';
      }
    }
    let utilLineHtml = "";
    if (um && (um.period_start || um.issue_date || um.paid_date || um.wear_m3 || um.wear_kwh || um.settlement_actual_cost_pln != null)) {
      const bits = [];
      if (um.period_start && um.period_end) bits.push(`📅 za okres ${fmtDateOnly(um.period_start)}–${fmtDateOnly(um.period_end)}`);
      if (isSemiSettlement && (um.settlement_actual_cost_pln != null || um.settlement_actual_kwh != null)) {
        const sParts = [];
        if (um.settlement_actual_kwh != null) sParts.push(`${Number(um.settlement_actual_kwh).toLocaleString("pl-PL", { maximumFractionDigits: 0 })} kWh`);
        if (um.settlement_actual_cost_pln != null) sParts.push(fmtPln(um.settlement_actual_cost_pln, ex.currency));
        const priorS = um.settlement_prior_forecast_pln != null ? ` (prognozy: ${fmtPln(um.settlement_prior_forecast_pln, ex.currency)})` : "";
        bits.push(`⚡ rzecz. 6m: ${sParts.join(" / ")}${priorS}`);
      } else {
        if (um.wear_m3) bits.push(`🔥 ${Number(um.wear_m3).toLocaleString("pl-PL", { maximumFractionDigits: 1 })} m³`);
        if (um.wear_kwh) bits.push(`⚡ ${Number(um.wear_kwh).toLocaleString("pl-PL", { maximumFractionDigits: 0 })} kWh`);
      }
      if (um.agreement_number) bits.push(`umowa ${um.agreement_number}`);
      if (um.issue_date) bits.push(`wyst. ${fmtDateOnly(um.issue_date)}`);
      if (um.paid_date) bits.push(`✅ opł. ${fmtDateOnly(um.paid_date)}`);
      else if (um.is_paid === false && um.due_date) bits.push(`⏳ termin ${fmtDateOnly(um.due_date)}`);
      if (bits.length) {
        utilLineHtml = `<div class="muted-note" style="font-size:11px;color:#93c5fd">${esc(bits.join(" • "))}</div>`;
      }
    }
    const amtHtml = isCreditAmt
      ? `<strong class="exp-amt-credit" title="Nadpłata / korekta na korzyść odbiorcy (pomniejsza sumę opłat)">${fmtPln(ex.amount, ex.currency)}</strong>`
      : `<strong>${fmtPln(ex.amount, ex.currency)}</strong>`;
    return `<tr data-exp-id="${ex.expense_id}">
      <td style="white-space:nowrap" data-sort-value="${esc(ex.expense_date || "")}">${esc(fmtDateOnly(ex.expense_date))}</td>
      <td>
        <div style="font-weight:600">${esc(ex.title)}${secTag}${recTag}${roleTag}${docBadge}${docNumTag}${vehTag}${itemsTag}</div>
        ${utilLineHtml}
        ${ex.merchant ? `<div class="muted-note" style="font-size:11px">🏪 ${esc(ex.merchant)}</div>` : ""}
        ${ex.notes ? `<div class="muted-note" style="font-size:11px">${esc(ex.notes)}</div>` : ""}
      </td>
      <td style="white-space:nowrap">${amtHtml}</td>
      <td><span class="pill pill-muted">${esc(ex.category)}</span></td>
      <td style="white-space:nowrap">
        ${payerBadgeHtml(ex)}
        <span class="muted-note" style="margin:0 2px">→</span>
        <span class="pill pill-purple" title="Kogo / czego dotyczy wydatek">${esc(benLbl(ex.beneficiary, ex.beneficiary_label))}</span>
      </td>
      <td>${scopePillHtml(ex.scope)}<div class="muted-note" style="font-size:11px;margin-top:2px">${esc(srcLbl)}${l3Tag}</div></td>
      <td style="white-space:nowrap">
        <div class="btn-row" style="gap:4px">
          ${recBtn}
          <button type="button" class="btn btn-secondary btn-sm" data-exp-edit="${ex.expense_id}" title="Edytuj wszystkie pola wydatku">✏️</button>
          <button type="button" class="btn btn-secondary btn-sm" data-exp-dup="${ex.expense_id}" title="Duplikuj jako nowy wydatek z dzisiejszą datą">📋</button>
          <button type="button" class="btn btn-danger btn-sm" data-exp-del="${ex.expense_id}" title="Usuń">🗑️</button>
        </div>
      </td>
    </tr>`;
  }

  function _renderSingleExpensesSummary(matched, totalLoaded) {
    const box = $("#exp-single-filter-summary");
    if (!box) return;
    const rows = Array.isArray(matched) ? matched : [];
    if (!rows.length) {
      box.innerHTML = `<span class="exp-single-stat"><span class="exp-single-stat-lbl">🧾 Wydatki / paragony:</span><strong>0</strong></span>
        <span class="exp-single-stat exp-single-stat-primary"><span class="exp-single-stat-lbl">💰 Suma:</span><strong>${fmtPln(0)}</strong></span>
        <span class="muted-note" style="font-size:11.5px">Brak pasujących wpisów dla aktywnego filtra.</span>`;
      return;
    }

    let receiptsCnt = 0;
    let totalLineItems = 0;
    const byCurr = new Map();
    const byPayer = new Map();
    let plnCount = 0;
    let plnSum = 0;
    let plnMax = 0;
    let minDate = "";
    let maxDate = "";

    for (const ex of rows) {
      const amt = Number(ex.amount || 0);
      const curr = String(ex.currency || "PLN").toUpperCase();
      byCurr.set(curr, (byCurr.get(curr) || 0) + amt);
      if (curr === "PLN") {
        plnCount += 1;
        plnSum += amt;
        if (amt > plnMax) plnMax = amt;
      }
      const itemsLen = Array.isArray(ex.items) ? ex.items.length : 0;
      const isReceipt =
        Boolean(ex.receipt_asset_uri) ||
        ex.source === "receipt" ||
        String(ex.source || "").startsWith("eparagon_") ||
        itemsLen > 0;
      if (isReceipt) receiptsCnt += 1;
      totalLineItems += itemsLen;

      for (const sh of _expensePayerShares(ex)) {
        const pb = sh.payer || "inne";
        const pe = byPayer.get(pb) || { sum: 0, cnt: 0 };
        pe.sum += sh.amount;
        pe.cnt += 1;
        byPayer.set(pb, pe);
      }

      const d = String(ex.expense_date || "").slice(0, 10);
      if (/^\d{4}-\d{2}-\d{2}$/.test(d)) {
        if (!minDate || d < minDate) minDate = d;
        if (!maxDate || d > maxDate) maxDate = d;
      }
    }

    const totalStr = Array.from(byCurr.entries())
      .sort((a, b) => (a[0] === "PLN" ? -1 : b[0] === "PLN" ? 1 : b[1] - a[1]))
      .map(([c, v]) => fmtPln(v, c))
      .join(" + ");

    const avgHtml = plnCount > 0
      ? `<span class="exp-single-stat" title="Średnia oraz maksymalna kwota pojedynczego wpisu w filtrze"><span class="exp-single-stat-lbl">📊 Śr.:</span><strong>${fmtPln(plnSum / plnCount)}</strong><span class="exp-single-stat-lbl">• maks. ${fmtPln(plnMax)}</span></span>`
      : "";

    const dateRangeHtml = minDate
      ? `<span class="exp-single-stat"><span class="exp-single-stat-lbl">📅 Okres:</span><strong>${minDate === maxDate ? esc(fmtDateOnly(minDate)) : `${esc(fmtDateOnly(minDate))} – ${esc(fmtDateOnly(maxDate))}`}</strong></span>`
      : "";

    const recSub =
      receiptsCnt === rows.length
        ? `${totalLineItems > 0 ? `• ${totalLineItems.toLocaleString("pl-PL")} poz.` : ""}`
        : `• w tym ${receiptsCnt} par.${totalLineItems > 0 ? ` (${totalLineItems.toLocaleString("pl-PL")} poz.)` : ""}`;

    const payerChips = Array.from(byPayer.entries())
      .sort((a, b) => b[1].sum - a[1].sum)
      .map(([pb, st]) => `<span class="pill pill-muted" style="font-size:11.5px">👤 ${esc(payerLbl(pb))}: <strong>${fmtPln(st.sum)}</strong> (${st.cnt})</span>`)
      .join("");

    const countNote = totalLoaded > rows.length ? ` <span class="exp-single-stat-lbl">/ ${totalLoaded}</span>` : "";

    box.innerHTML = `
      <span class="exp-single-stat exp-single-stat-primary"><span class="exp-single-stat-lbl">💰 Łącznie:</span><strong>${esc(totalStr)}</strong></span>
      <span class="exp-single-stat"><span class="exp-single-stat-lbl">🧾 ${receiptsCnt === rows.length ? "Paragonów" : "Wpisów"}:</span><strong>${rows.length}</strong>${countNote}${recSub ? ` <span class="exp-single-stat-lbl">${esc(recSub)}</span>` : ""}</span>
      ${avgHtml}
      ${dateRangeHtml}
      ${payerChips ? `<span class="exp-single-stats-payers">${payerChips}</span>` : ""}
    `;
  }

  function _paintSingleExpensesChunk() {
    const tbody = $("#expenses-single-tbody");
    if (!tbody) return;
    const footer = _ensureLazyFooterAfterTable(tbody, "exp-single-lazy-footer");
    const uniHandle = window.AlfredListKit?.getEnhanced?.("expenses-single-tbody");
    const f = uniHandle?.getFilter ? uniHandle.getFilter() : { query: "", dateFrom: "", dateTo: "" };
    const q = (f.query || "").trim().toLowerCase();
    const allRows = expensesSingleRowsCache || [];
    const matched = allRows.filter((ex) => {
      if (q) {
        const hay = `${ex.title || ""} ${ex.merchant || ""} ${ex.notes || ""} ${ex.category || ""} ${_payerSearchTokens(ex)} ${benLbl(ex.beneficiary, ex.beneficiary_label)} ${ex.expense_date || ""} ${ex.expense_date ? fmtDateOnly(ex.expense_date) : ""} ${ex.amount || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      if (f.dateFrom || f.dateTo) {
        const ms = window.AlfredListKit?.parseAnyDateMs ? window.AlfredListKit.parseAnyDateMs(ex.expense_date || "") : null;
        if (window.AlfredListKit?.matchesDateFilter && !window.AlfredListKit.matchesDateFilter(ms, f.dateFrom, f.dateTo)) {
          return false;
        }
      }
      return true;
    });

    _renderSingleExpensesSummary(matched, allRows.length);

    if (expensesSingleSort.dir && expensesSingleSort.dataColIndex >= 0) {
      const col = expensesSingleSort.dataColIndex;
      const mul = expensesSingleSort.dir === "desc" ? -1 : 1;
      const strCmp = (a, b) => String(a || "").localeCompare(String(b || ""), "pl", { numeric: true, sensitivity: "base" }) * mul;
      matched.sort((a, b) => {
        if (col === 0) return strCmp(a.expense_date || "", b.expense_date || "");
        if (col === 1) return strCmp(`${a.title || ""} ${a.merchant || ""}`, `${b.title || ""} ${b.merchant || ""}`);
        if (col === 2) return ((Number(a.amount || 0) - Number(b.amount || 0)) * mul);
        if (col === 3) return strCmp(a.category || "", b.category || "");
        if (col === 4) return strCmp(`${payerLbl(a.paid_by)} ${benLbl(a.beneficiary, a.beneficiary_label)}`, `${payerLbl(b.paid_by)} ${benLbl(b.beneficiary, b.beneficiary_label)}`);
        if (col === 5) return strCmp(`${a.scope || ""} ${SOURCE_LABELS[a.source] || a.source || ""}`, `${b.scope || ""} ${SOURCE_LABELS[b.source] || b.source || ""}`);
        return 0;
      });
    }

    if (!matched.length) {
      tbody.innerHTML = `<tr><td colspan="7" class="muted-note">Brak wydatków spełniających filtry. Dodaj wydatek ręcznie, wgraj paragon powyżej lub wyślij zdjęcie paragonu na Signalu!</td></tr>`;
      if (footer) footer.classList.add("hidden");
      if (uniHandle?.setExternalCount) uniHandle.setExternalCount(0, 0, allRows.length);
      return;
    }

    const slice = matched.slice(0, expensesSingleRenderLimit);
    const showSecPill = ($("#exp-filter-section")?.value || "purchases") === "all";
    tbody.innerHTML = slice.map((ex) => _expenseSingleRowHtml(ex, { showSectionPill: showSecPill, previewBox: "#exp-receipt-preview" })).join("");
    if (uniHandle?.setExternalCount) uniHandle.setExternalCount(slice.length, matched.length, allRows.length);

    if (footer) {
      const rem = Math.max(0, matched.length - slice.length);
      if (rem > 0) {
        footer.classList.remove("hidden");
        footer.innerHTML = `<span class="muted-note">Wyświetlono ${slice.length} z ${matched.length} wydatków (przewiń, aby doładować kolejne)</span>
          <div class="btn-row" style="gap:6px">
            <button type="button" class="btn btn-secondary btn-xs" id="btn-exp-single-more">⬇ Załaduj kolejne ${Math.min(EXP_SINGLE_CHUNK, rem)}</button>
            <button type="button" class="btn btn-ghost btn-xs" id="btn-exp-single-all">Pokaż wszystkie (${matched.length})</button>
          </div>`;
        $("#btn-exp-single-more")?.addEventListener("click", () => {
          expensesSingleRenderLimit += EXP_SINGLE_CHUNK;
          _paintSingleExpensesChunk();
        });
        $("#btn-exp-single-all")?.addEventListener("click", () => {
          expensesSingleRenderLimit = matched.length;
          _paintSingleExpensesChunk();
        });
        if (window.AlfredListKit?.observeLoadMore) {
          window.AlfredListKit.observeLoadMore(footer, () => {
            if (expensesSingleRenderLimit < matched.length) {
              expensesSingleRenderLimit += EXP_SINGLE_CHUNK;
              _paintSingleExpensesChunk();
            }
          }, { rootMargin: "240px 0px" });
        }
      } else {
        footer.classList.add("hidden");
      }
    }
  }

  function renderSingleExpensesTable(data) {
    expensesSingleRowsCache = Array.isArray(data?.expenses) ? data.expenses : [];
    expensesSingleRenderLimit = EXP_SINGLE_CHUNK;
    _paintSingleExpensesChunk();
  }

  function renderRecurringExpensesTable(data) {
    const tbody = $("#expenses-recurring-tbody");
    if (!tbody) return;
    const allRecs = Array.from(data.recurring || []);
    const billsBar = $("#exp-bills-summary-bar");
    if (billsBar) {
      const actCyclic = allRecs.filter((r) => r.active && r.cadence !== "once");
      const actFixed = actCyclic.filter((r) => !r.is_variable_amount);
      const actVar = actCyclic.filter((r) => r.is_variable_amount);
      const actOnce = allRecs.filter((r) => r.active && r.cadence === "once");
      const monthlyFix = actFixed.reduce((acc, r) => acc + Number(r.monthly_equivalent || 0), 0);
      const onceSum = actOnce.reduce((acc, r) => acc + Number(r.amount || 0), 0);
      const histRows = Array.isArray(data.bills_history) ? data.bills_history : [];
      const histSum = histRows.reduce((acc, x) => acc + Number(x.amount || 0), 0);
      billsBar.innerHTML = `
        <span class="exp-single-stat exp-single-stat-primary"><span class="exp-single-stat-lbl">🔁 Stałe / mies.:</span><strong>${fmtPln(monthlyFix)}</strong></span>
        <span class="exp-single-stat"><span class="exp-single-stat-lbl">📋 Cyklicznych:</span><strong>${actCyclic.length}</strong> <span class="exp-single-stat-lbl">(stałe: ${actFixed.length} • zmienne: ${actVar.length})</span></span>
        <span class="exp-single-stat"><span class="exp-single-stat-lbl">1️⃣ Zaplanowane jednorazowe:</span><strong>${actOnce.length}</strong>${onceSum > 0 ? ` <span class="exp-single-stat-lbl">(${fmtPln(onceSum)})</span>` : ""}</span>
        <span class="exp-single-stat"><span class="exp-single-stat-lbl">📚 Zaksięgowane opłaty:</span><strong>${histRows.length}</strong> <span class="exp-single-stat-lbl">(${fmtPln(histSum)})</span></span>
      `;
    }

    let rows = allRecs.slice();
    const fPayer = $("#rec-filter-payer")?.value || "all";
    const fBen = $("#rec-filter-ben")?.value || "all";
    const fType = $("#rec-filter-type")?.value || "all";
    if (fPayer !== "all") {
      rows = rows.filter((r) =>
        _mfMatch(r, fPayer, {
          test: (row, tok) => {
            if (tok === "split") return Boolean(row.is_split_payer || (Array.isArray(row.payer_splits) && row.payer_splits.length >= 2));
            if (String(row.paid_by || "").toLowerCase() === tok) return true;
            return Array.isArray(row.payer_splits) && row.payer_splits.some((s) => String(s?.payer || "").toLowerCase() === tok);
          },
        })
      );
    }
    if (fBen !== "all") rows = rows.filter((r) => _mfMatch(r.beneficiary || "", fBen));
    if (fType !== "all") {
      rows = rows.filter((r) =>
        _mfMatch(r, fType, {
          test: (row, tok) => {
            if (tok === "recurring") return row.cadence !== "once";
            if (tok === "once") return row.cadence === "once";
            if (tok === "fixed") return !row.is_variable_amount;
            if (tok === "variable") return !!row.is_variable_amount;
            if (tok === "active") return !!row.active;
            if (tok === "paused") return !row.active;
            return true;
          },
        })
      );
    }

    if (!rows.length) {
      tbody.innerHTML = `<tr><td colspan="7" class="muted-note">Brak opłat spełniających filtry. Dodaj opłatę cykliczną lub jednorazową w „➕ Dodaj wydatek / Skan”.</td></tr>`;
      return;
    }
    const todayStr = todayIso();
    tbody.innerHTML = rows
      .map((r) => {
        const isOnce = r.cadence === "once" || r.is_one_time;
        const cadBase = CADENCE_LABELS[r.cadence] || r.cadence;
        const cadLbl = !isOnce && (r.interval_count || 1) > 1 ? `co ${r.interval_count}× ${cadBase.toLowerCase().replace(/^co\s+/, "")}` : cadBase;
        const domLbl = !isOnce && r.day_of_month ? ` (dzień ${r.day_of_month}.)` : "";
        const isOverdue = r.active && r.next_due_date && r.next_due_date < todayStr;
        const semiSched = r.utility_schedule && r.utility_schedule.billing_cycle === "semi_annual_with_forecasts" ? r.utility_schedule : null;
        const dueExtra = semiSched
          ? (semiSched.current_forecasts?.next_due_date
              ? `<div class="muted-note" style="font-size:10.5px;margin-top:3px">🔮 Prognoza: <strong>${fmtPln(semiSched.current_forecasts.next_amount_pln, r.currency)}</strong></div>`
              : `<div class="muted-note" style="font-size:10.5px;margin-top:3px">⚖️ Rozl.: <strong>${esc(semiSched.next_settlement_label || "Sty / Lip")}</strong></div>`)
          : "";
        const prepaidCnt = Number(r.prepaid_ahead_count || semiSched?.current_forecasts?.prepaid_ahead_count || 0);
        const prepaidUntil = r.prepaid_until || semiSched?.current_forecasts?.prepaid_until || null;
        const pendingFcs = Array.isArray(r.pending_forecasts) ? r.pending_forecasts : [];
        const prepaidPill = prepaidCnt > 0
          ? `<div class="mt-4"><span class="pill pill-ok" style="font-size:10px;padding:1px 5px" title="Prognozy opłacone z góry zostały automatycznie zaksięgowane">⚡ Opłacone do przodu (${prepaidCnt} ${prepaidCnt === 1 ? "rata" : (prepaidCnt <= 4 ? "raty" : "rat")}${prepaidUntil ? ` do ${esc(fmtDateOnly(prepaidUntil))}` : ""})</span></div>`
          : "";
        const dueStatus = isOnce && !r.active && r.logged_count > 0
          ? '<div class="mt-4"><span class="pill pill-ok" style="font-size:10px;padding:1px 5px">✅ Opłacona</span></div>'
          : r.paid_this_month
          ? `<div class="mt-4"><span class="pill pill-ok" style="font-size:10px;padding:1px 5px">✅ Opłacone w tym mies.</span></div>${prepaidPill}`
          : prepaidPill || (isOverdue
          ? '<div class="mt-4"><span class="pill pill-warn" style="font-size:10px;padding:1px 5px">⚠️ Termin minął</span></div>'
          : "");
        let amtCell = "";
        if (r.is_variable_amount) {
          if (semiSched) {
            const avgTxt = semiSched.monthly_real_avg_pln != null
              ? `<strong>~${fmtPln(semiSched.monthly_real_avg_pln, r.currency)}/mies.</strong>`
              : `<span class="pill pill-warn">〰️ Kwota zmienna</span>`;
            const subBits = [];
            if (semiSched.last_monthly_installment_pln != null) subBits.push(`rata prog.: ${fmtPln(semiSched.last_monthly_installment_pln, r.currency)}`);
            const ls = semiSched.last_settlement;
            let lsHtml = "";
            if (ls) {
              const bal = Number(ls.balance_pln || 0);
              const balCls = bal < -0.005 ? "color:#34d399" : bal > 0.005 ? "color:#fbbf24" : "color:#cbd5e1";
              const balLbl = bal < -0.005 ? `nadpł. ${fmtPln(Math.abs(bal), r.currency)}` : (bal > 0.005 ? `wyrówn. +${fmtPln(bal, r.currency)}` : "na zero");
              const actTxt = ls.actual_cost_pln != null ? `${fmtPln(ls.actual_cost_pln, r.currency)} • ` : "";
              lsHtml = `<div class="muted-note" style="font-size:10.5px;margin-top:2px">Ost. rozl.: ${esc(actTxt)}<span style="${balCls};font-weight:600">${esc(balLbl)}</span></div>`;
            }
            amtCell = `${avgTxt}${subBits.length ? `<div class="muted-note" style="font-size:11px;margin-top:2px">${esc(subBits.join(" • "))}</div>` : ""}${lsHtml}`;
          } else {
            const hist = [];
            if (r.last_actual_amount != null) hist.push(`ost: ${fmtPln(r.last_actual_amount, r.currency)}`);
            if (r.avg_actual_amount != null) hist.push(`śr: ${fmtPln(r.avg_actual_amount, r.currency)}`);
            amtCell = `<span class="pill pill-warn">〰️ Kwota zmienna</span>` + (hist.length ? `<div class="muted-note" style="font-size:11px;margin-top:3px">${esc(hist.join(" • "))}</div>` : `<div class="muted-note" style="font-size:11px;margin-top:3px">Podaj przy księgowaniu</div>`);
          }
        } else if (isOnce) {
          amtCell = `<strong>${fmtPln(r.amount, r.currency)}</strong><div class="muted-note" style="font-size:11px">opłata jednorazowa</div>`;
        } else {
          const hist = Array.isArray(r.amount_history) ? r.amount_history : [];
          const nextChg = r.next_rate_change && r.next_rate_change.effective_from
            ? `<div class="rec-next-rate-pill" title="Zaplanowana zmiana stawki (nie zmieni już zaksięgowanych wpisów)">↗ od ${esc(fmtDateOnly(r.next_rate_change.effective_from))}: ${fmtPln(r.next_rate_change.amount, r.currency)}</div>`
            : "";
          const histBadge = hist.length > 1
            ? `<div class="rec-rate-hist-badge" title="${esc("Historia stawek:\n" + hist.map((h) => `• od ${fmtDateOnly(h.effective_from)}: ${fmtPln(h.amount, r.currency)}${h.note ? ` (${h.note})` : ""}`).join("\n"))}">📈 ${hist.length} ${hist.length <= 4 ? "stawki" : "stawek"}</div>`
            : "";
          amtCell = `<strong>${fmtPln(r.amount, r.currency)}</strong><div class="muted-note" style="font-size:11px">~${fmtPln(r.monthly_equivalent, r.currency)}/mies.</div>${nextChg}${histBadge}`;
        }
        const vehTag = r.vehicle_name ? ` <span class="pill pill-warn" style="font-size:10px;padding:1px 5px">🚗 ${esc(r.vehicle_name)}</span>` : "";
        const statePill = r.active
          ? '<span class="pill pill-ok">Aktywna</span>'
          : isOnce && r.logged_count > 0
          ? '<span class="pill pill-blue">Zrealizowana</span>'
          : '<span class="pill pill-muted">Wstrzymana</span>';
        const pendingMiniHtml = pendingFcs.length
          ? `<div class="mt-4" style="display:flex;flex-direction:column;gap:3px">${pendingFcs.slice(0, 3).map((pf) => `<div style="display:flex;align-items:center;gap:5px;flex-wrap:wrap;font-size:11px"><span class="pill pill-warn" style="font-size:10px;padding:1px 5px">⏳ ${esc(pf.due_date ? fmtDateOnly(pf.due_date) : "prognoza")}: <strong>${fmtPln(pf.amount, pf.currency || r.currency)}</strong></span><button type="button" class="btn btn-secondary btn-xs" style="padding:1px 6px;font-size:10px" data-book-pending-fc="${esc(pf.external_key || "")}" data-book-pending-acc="${Number(pf.account_id || 0)}" data-book-pending-doc="${esc(pf.document_number || "")}" title="Zaksięguj tę prognozę ręcznie jako opłaconą (opłacone w portalu księgują się automatycznie)">💸 Zaksięguj</button></div>`).join("")}${pendingFcs.length > 3 ? `<div class="muted-note" style="font-size:10.5px">+${pendingFcs.length - 3} kolejnych oczekujących prognoz…</div>` : ""}</div>`
          : "";
        const schedCellHtml = semiSched
          ? `<span class="rec-semi-badge" title="Rozliczenie rzeczywiste 2× w roku (Styczeń i Lipiec) + miesięczne prognozy na 6 miesięcy; opłacone do przodu prognozy księgowane automatycznie">⚡ Rozl. 2×/rok (Sty / Lip) + prognozy 6m</span>
             <div class="muted-note" style="font-size:11px;margin-top:3px">
               ${semiSched.current_forecasts ? `🔮 Prognozy: <strong>${semiSched.current_forecasts.paid_count}/${semiSched.current_forecasts.installments_count}</strong> opł.${semiSched.current_forecasts.prepaid_ahead_count > 0 ? ` (⚡ ${semiSched.current_forecasts.prepaid_ahead_count} do przodu)` : ""}` : "⚖️ Cykl półroczny"}
               ${semiSched.meters_count > 1 ? ` • ${semiSched.meters_count} liczniki` : ""}
               ${semiSched.next_settlement_label ? ` • Nast.: <strong>${esc(semiSched.next_settlement_label)}</strong>` : ""}
             </div>${pendingMiniHtml}`
          : `<span class="pill ${isOnce ? "pill-blue" : "pill-purple"}">${esc(cadLbl)}${esc(domLbl)}</span>
             <div class="muted-note" style="font-size:11px">${r.auto_log ? "⚙️ Auto-księgowanie" : "🔔 Przypomnienie / ręczne"} • -${r.remind_days_before}d</div>${pendingMiniHtml}`;
        return `<tr data-rec-id="${r.recurring_id}" style="${r.active ? "" : "opacity:.58"}">
          <td style="white-space:nowrap" data-sort-value="${esc(r.next_due_date || "")}"><strong>${esc(fmtDateOnly(r.next_due_date))}</strong>${dueExtra}${dueStatus}</td>
          <td>
            <div style="font-weight:600">${esc(r.title)}${vehTag}</div>
            ${r.merchant ? `<div class="muted-note" style="font-size:11px">🏪 ${esc(r.merchant)}</div>` : ""}
            ${r.end_date ? `<div class="muted-note" style="font-size:11px">🏁 Do: ${esc(fmtDateOnly(r.end_date))}</div>` : ""}
            ${r.notes ? `<div class="muted-note" style="font-size:11px">${esc(r.notes)}</div>` : ""}
          </td>
          <td style="white-space:nowrap">${amtCell}</td>
          <td>${schedCellHtml}</td>
          <td>
            <div><span class="pill pill-muted">${esc(r.category)}</span></div>
            <div class="mt-4" style="white-space:nowrap">
              ${payerBadgeHtml(r)}
              <span class="muted-note">→</span>
              <span class="pill pill-purple" title="Dotyczy">${esc(benLbl(r.beneficiary, r.beneficiary_label))}</span>
            </div>
          </td>
          <td>${scopePillHtml(r.scope)} ${statePill}</td>
          <td style="white-space:nowrap">
            <div class="btn-row" style="gap:4px">
              <button type="button" class="btn btn-primary btn-sm" data-rec-log-now="${r.recurring_id}" title="${r.is_variable_amount ? "Podaj kwotę i zaksięguj opłatę" : "Zaksięguj / oznacz jako opłaconą"}">💸</button>
              ${(!isOnce && !r.is_variable_amount) ? `<button type="button" class="btn btn-secondary btn-sm" data-rec-backfill="${r.recurring_id}" title="Zaksięguj tę stałą opłatę wstecz za wybrany okres">📅</button>` : ""}
              <button type="button" class="btn btn-secondary btn-sm" data-rec-edit="${r.recurring_id}" title="Edytuj wszystkie pola opłaty">✏️</button>
              <button type="button" class="btn btn-secondary btn-sm" data-rec-toggle="${r.recurring_id}" data-next-active="${r.active ? "0" : "1"}" title="${r.active ? "Wstrzymaj" : "Aktywuj"}">${r.active ? "⏸️" : "▶️"}</button>
              <button type="button" class="btn btn-danger btn-sm" data-rec-del="${r.recurring_id}" title="Usuń">🗑️</button>
            </div>
          </td>
        </tr>`;
      })
      .join("");
  }

  let billsHistoryRoleFilter = "all";

  function _classifyBillHistoryRole(ex) {
    const um = ex?.utility_meta && typeof ex.utility_meta === "object" ? ex.utility_meta : {};
    const role = String(um.billing_role || "").toLowerCase();
    if (role === "forecast" || Boolean(um.is_forecast)) return "forecast";
    if (
      role === "settlement" ||
      um.settlement_actual_cost_pln != null ||
      ((ex?.source === "eparagon_tauron" || ex?.source === "eparagon_myorlen") && !um.is_interest_note && role !== "interest_note")
    ) {
      return "settlement";
    }
    return "other";
  }

  function renderBillsHistoryTable(data) {
    const tbody = $("#expenses-bills-history-tbody");
    const sumBox = $("#exp-bills-history-summary");
    if (!tbody) return;
    const allRows = Array.isArray(data?.bills_history) ? data.bills_history : [];
    const roleCounts = { all: allRows.length, settlement: 0, forecast: 0, other: 0 };
    for (const r of allRows) {
      roleCounts[_classifyBillHistoryRole(r)] += 1;
    }
    document.querySelectorAll("#bills-history-role-pills [data-bills-role]").forEach((btn) => {
      const k = btn.getAttribute("data-bills-role") || "all";
      const act = k === billsHistoryRoleFilter;
      btn.classList.toggle("is-active", act);
      btn.setAttribute("aria-pressed", act ? "true" : "false");
    });

    const rows = billsHistoryRoleFilter === "all"
      ? allRows
      : allRows.filter((x) => _classifyBillHistoryRole(x) === billsHistoryRoleFilter);

    if (sumBox) {
      const totalAmt = rows.reduce((acc, x) => acc + Number(x.amount || 0), 0);
      const filteredSuffix = billsHistoryRoleFilter !== "all" ? ` <span class="exp-single-stat-lbl">/ ${allRows.length}</span>` : "";
      sumBox.innerHTML = `
        <span class="exp-single-stat exp-single-stat-primary"><span class="exp-single-stat-lbl">💰 Suma opłat:</span><strong>${fmtPln(totalAmt)}</strong></span>
        <span class="exp-single-stat"><span class="exp-single-stat-lbl">🧾 Wpisów:</span><strong>${rows.length}</strong>${filteredSuffix} <span class="exp-single-stat-lbl">(⚖️ rozliczenia: ${roleCounts.settlement} • 🔮 prognozy: ${roleCounts.forecast} • 🔁 stałe/inne: ${roleCounts.other})</span></span>
      `;
    }
    if (!rows.length) {
      tbody.innerHTML = `<tr><td colspan="7" class="muted-note">${allRows.length ? "Brak opłat w wybranym filtrze typu." : "Brak jeszcze zaksięgowanych opłat. Zaksięguj opłatę przyciskiem 💸 powyżej albo dodaj jednorazową opłatę / skan faktury w „➕ Dodaj wydatek / Skan”."}</td></tr>`;
      return;
    }
    tbody.innerHTML = rows
      .map((ex) => _expenseSingleRowHtml(ex, { showSectionPill: false, previewBox: "#exp-bills-receipt-preview" }))
      .join("");
  }

  // =========================================================================
  // 2c. MEDIA / UTILITIES ANALYTICS SUBTAB (#subpanel-expenses-utilities)
  // =========================================================================

  let utilitiesCache = null;
  const utilitiesUiState = {
    utilityType: "gas",
    periodMode: "rolling_12m",
    year: "",
    metric: "wear_m3", // 'wear_m3' | 'wear_kwh' | 'cost_pln' | 'unit_price_m3' | 'unit_price_kwh'
    agreementNumber: "",
    selectedMonth: "", // optional clicked month filter for invoice table
  };

  const UTIL_ALLOWED_METRICS = {
    gas: ["wear_m3", "wear_kwh", "cost_pln", "unit_price_m3", "unit_price_kwh"],
    electricity: ["wear_kwh", "cost_pln", "unit_price_kwh"],
    energy: ["wear_kwh", "cost_pln", "unit_price_kwh"],
    water: ["wear_m3", "cost_pln", "unit_price_m3"],
    heating: ["cost_pln"],
    all: ["cost_pln"],
  };

  function _getAllowedUtilMetrics(ut, data) {
    if (data && Array.isArray(data.allowed_metrics) && data.allowed_metrics.length && data.utility_type === ut) {
      return data.allowed_metrics;
    }
    return UTIL_ALLOWED_METRICS[ut] || ["cost_pln"];
  }

  function _disabledMetricReason(ut, metric) {
    if (ut === "all") return "Dla widoku Wszystkie sens ma wyłącznie zestawienie po koszcie (PLN)";
    if (ut === "electricity") return "Metryka m³ nie dotyczy prądu";
    if (ut === "energy") return "Metryka m³ nie ma sensu dla łącznej energii (Gaz + Prąd) — użyj kWh lub PLN";
    if (ut === "water") return "Metryka kWh nie dotyczy wody — użyj m³ lub PLN";
    return `Metryka ${metric} nie dotyczy wybranego medium`;
  }

  function _coerceUtilMetric(ut, curMetric, data) {
    const allowed = _getAllowedUtilMetrics(ut, data);
    if (ut === "all") return "cost_pln";
    const months = Array.isArray(data?.months) ? data.months : [];
    const hasM3 = !data || months.some((m) => Number(m.wear_m3 || 0) > 0 || Number(m.prev_wear_m3 || 0) > 0);
    const hasKwh = !data || months.some((m) => Number(m.wear_kwh || 0) > 0 || Number(m.prev_wear_kwh || 0) > 0);
    let nextM = curMetric || "cost_pln";
    if (!allowed.includes(nextM)) {
      if ((ut === "electricity" || ut === "energy") && nextM === "wear_m3") nextM = hasKwh ? "wear_kwh" : "cost_pln";
      else if ((ut === "electricity" || ut === "energy") && nextM === "unit_price_m3") nextM = hasKwh ? "unit_price_kwh" : "cost_pln";
      else if (ut === "water" && nextM === "wear_kwh") nextM = hasM3 ? "wear_m3" : "cost_pln";
      else if (ut === "water" && nextM === "unit_price_kwh") nextM = hasM3 ? "unit_price_m3" : "cost_pln";
      else nextM = allowed.includes("wear_kwh") && hasKwh ? "wear_kwh" : (allowed.includes("wear_m3") && hasM3 ? "wear_m3" : "cost_pln");
    }
    if (data) {
      if (!hasM3 && (nextM === "wear_m3" || nextM === "unit_price_m3")) {
        nextM = allowed.includes("wear_kwh") && hasKwh ? "wear_kwh" : "cost_pln";
      }
      if (!hasKwh && (nextM === "wear_kwh" || nextM === "unit_price_kwh")) {
        nextM = allowed.includes("wear_m3") && hasM3 ? "wear_m3" : "cost_pln";
      }
    }
    return allowed.includes(nextM) ? nextM : "cost_pln";
  }

  function _syncUtilTypeAndMetricPills(data) {
    const ut = utilitiesUiState.utilityType || "gas";
    const isEnergy = ut === "energy";
    const frame = $("#util-energy-frame");
    if (frame) {
      frame.classList.toggle("is-energy-active", isEnergy);
      frame.setAttribute("data-energy-active", isEnergy ? "1" : "0");
    }
    const availMap = {};
    (data?.available_utilities || []).forEach((u) => { availMap[u.id] = u.count || 0; });
    const hasAvail = Object.keys(availMap).length > 0;
    document.querySelectorAll("#util-type-pills [data-util-type]").forEach((btn) => {
      const bt = btn.getAttribute("data-util-type");
      const isAct = bt === ut;
      const isEnergyMember = isEnergy && (bt === "gas" || bt === "electricity");
      btn.classList.toggle("is-active", isAct);
      btn.classList.toggle("is-energy-member", isEnergyMember);
      btn.setAttribute("aria-pressed", (isAct || isEnergyMember) ? "true" : "false");
      if (hasAvail && bt !== "all" && bt !== "gas" && bt !== "energy" && (availMap[bt] || 0) === 0) {
        btn.style.opacity = "0.52";
        btn.title = "Brak jeszcze faktur dla tego medium w bazie";
      } else if (bt !== "energy") {
        btn.style.opacity = "";
        btn.title = "";
      }
    });
    const allowed = _getAllowedUtilMetrics(ut, data);
    utilitiesUiState.metric = _coerceUtilMetric(ut, utilitiesUiState.metric, data);
    document.querySelectorAll("#util-metric-pills [data-util-metric]").forEach((btn) => {
      const m = btn.getAttribute("data-util-metric");
      const ok = allowed.includes(m);
      const on = ok && m === utilitiesUiState.metric;
      btn.disabled = !ok;
      btn.classList.remove("hidden");
      btn.classList.toggle("is-disabled", !ok);
      btn.classList.toggle("is-active", on);
      btn.setAttribute("aria-disabled", ok ? "false" : "true");
      btn.setAttribute("aria-pressed", on ? "true" : "false");
      btn.title = ok ? (UTIL_METRIC_META[m]?.label || "") : _disabledMetricReason(ut, m);
    });
  }

  const UTIL_METRIC_META = {
    wear_m3: { label: "Zużycie (m³)", unit: "m³", digits: 1, titleVerb: "zużycia gazu (m³)" },
    wear_kwh: { label: "Energia (kWh)", unit: "kWh", digits: 0, titleVerb: "zużycia energii (kWh)" },
    cost_pln: { label: "Koszt (PLN)", unit: "zł", digits: 2, titleVerb: "kosztów (PLN)" },
    unit_price_m3: { label: "Cena jedn. (zł/m³)", unit: "zł/m³", digits: 2, titleVerb: "efektywnej ceny (zł/m³)" },
    unit_price_kwh: { label: "Cena jedn. (zł/kWh)", unit: "zł/kWh", digits: 2, titleVerb: "efektywnej ceny (zł/kWh)" },
  };

  function _fmtUtilNum(val, digits = 1) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
    return Number(val).toLocaleString("pl-PL", { minimumFractionDigits: digits, maximumFractionDigits: digits });
  }

  function _deltaBadgeHtml(pct, { suffix = "r/r" } = {}) {
    if (pct === null || pct === undefined || Number.isNaN(Number(pct))) {
      return `<span class="util-delta-badge is-neutral">brak bazy r/r</span>`;
    }
    const n = Number(pct);
    const sign = n > 0 ? "+" : "";
    const arrow = n > 0.5 ? "▲" : n < -0.5 ? "▼" : "●";
    const cls = n <= -0.5 ? "is-good" : n <= 0.5 ? "is-neutral" : n <= 15 ? "is-warn" : "is-bad";
    return `<span class="util-delta-badge ${cls}">${arrow} ${sign}${_fmtUtilNum(n, 1)}%${suffix ? ` ${suffix}` : ""}</span>`;
  }

  async function loadUtilitiesPanel() {
    const kpiBox = $("#util-kpi-cards");
    const stage = $("#util-yoy-chart-stage");
    if (!kpiBox && !stage) return;
    const qs = new URLSearchParams();
    qs.set("utility_type", utilitiesUiState.utilityType || "gas");
    qs.set("period_mode", utilitiesUiState.periodMode || "rolling_12m");
    if (utilitiesUiState.periodMode === "year" && utilitiesUiState.year) {
      qs.set("year", String(utilitiesUiState.year));
    }
    qs.set("include_forecasts", $("#util-opt-forecasts")?.checked === false ? "0" : "1");
    qs.set("include_interest_notes", $("#util-opt-interest")?.checked ? "1" : "0");
    qs.set("allocation_mode", $("#util-alloc-mode")?.value || "period");
    if (utilitiesUiState.agreementNumber) {
      qs.set("agreement_number", utilitiesUiState.agreementNumber);
    }
    try {
      const data = await apiJson(`/api/expenses/utilities/analytics?${qs.toString()}`);
      utilitiesCache = data;
      // Populate available meters / agreements dropdown (shown when > 1 meter exists under account)
      const meterGrp = $("#util-meter-group");
      const meterSel = $("#util-meter-select");
      const meters = Array.isArray(data.available_meters) ? data.available_meters : [];
      if (meterGrp && meterSel) {
        if (meters.length > 1) {
          const curAgr = utilitiesUiState.agreementNumber || data.agreement_number || "";
          meterSel.innerHTML =
            `<option value="">Wszystkie liczniki / umowy (${meters.length})</option>` +
            meters
              .map((m) => `<option value="${esc(m.agreement_number)}"${m.agreement_number === curAgr ? " selected" : ""}>${esc(m.label || m.agreement_number)}</option>`)
              .join("");
          meterGrp.classList.remove("hidden");
        } else {
          meterGrp.classList.add("hidden");
          utilitiesUiState.agreementNumber = "";
        }
      }
      // Populate available years dropdown
      const yrSel = $("#util-year-select");
      if (yrSel && Array.isArray(data.available_years) && data.available_years.length) {
        const curYr = String(utilitiesUiState.year || data.year || data.available_years[0]);
        yrSel.innerHTML = data.available_years
          .map((y) => `<option value="${y}"${String(y) === curYr ? " selected" : ""}>Rok ${y}</option>`)
          .join("");
        utilitiesUiState.year = yrSel.value;
        yrSel.classList.toggle("hidden", utilitiesUiState.periodMode !== "year");
      }
      // Sync grouped Energia / medium pills + dynamically disable invalid metrics
      _syncUtilTypeAndMetricPills(data);
      // Update top sync button label contextually for Gas / Electricity / Energy / All
      const isElec = utilitiesUiState.utilityType === "electricity";
      const syncBtn = $("#btn-util-sync-myorlen");
      if (syncBtn) {
        if (isElec) {
          syncBtn.textContent = "⚡ Synchronizuj Mój TAURON";
          syncBtn.title = "Odśwież faktury i zużycie prądu z konta Mój TAURON";
        } else if (utilitiesUiState.utilityType === "gas") {
          syncBtn.textContent = "🔥 Synchronizuj myORLEN";
          syncBtn.title = "Odśwież faktury i daty płatności z eBOK myORLEN";
        } else if (utilitiesUiState.utilityType === "energy") {
          syncBtn.textContent = "⚡🔥 Synchronizuj Gaz + Prąd";
          syncBtn.title = "Odśwież faktury z eBOK myORLEN i Mój TAURON";
        } else {
          syncBtn.textContent = "🔄 Synchronizuj media";
          syncBtn.title = "Odśwież faktury ze wszystkich podłączonych kont mediów (myORLEN + Mój TAURON)";
        }
      }
      renderUtilitiesPanel();
    } catch (err) {
      if (kpiBox) kpiBox.innerHTML = `<div class="alert alert-err" style="grid-column:1/-1">Błąd ładowania analizy mediów: ${esc(err.message)}</div>`;
    }
  }

  function renderUtilitiesPanel() {
    const data = utilitiesCache;
    if (!data) return;
    const ut = data.utility_type || "gas";
    const isElec = ut === "electricity";
    const isEnergy = ut === "energy";
    const isAllUt = ut === "all";
    const isWater = ut === "water";
    const curByUt = data.current_by_utility || {};

    _syncUtilTypeAndMetricPills(data);
    document.querySelectorAll("#util-period-pills [data-util-period]").forEach((btn) => {
      const p = btn.getAttribute("data-util-period");
      const on = p === utilitiesUiState.periodMode;
      btn.classList.toggle("is-active", on);
      btn.setAttribute("aria-pressed", on ? "true" : "false");
    });
    $("#util-year-select")?.classList.toggle("hidden", utilitiesUiState.periodMode !== "year");

    // 1. Render 4 KPI Cards tailored to selected medium
    const kpiBox = $("#util-kpi-cards");
    if (kpiBox) {
      const cur = data.kpis?.current || {};
      const prev = data.kpis?.previous_yoy || {};
      const del = data.kpis?.deltas || {};
      const latest = data.kpis?.latest_invoice;
      const nextUnpaid = data.kpis?.next_unpaid;
      const cmpNote = del.comparable_months > 0
        ? `vs ${del.comparable_months} wsp. mies. rok wcześniej`
        : "brak pełnego roku bazowego";

      const latestVol = (isElec || isEnergy)
        ? (latest?.settlement_actual_kwh
            ? `${_fmtUtilNum(latest.settlement_actual_kwh, 0)} kWh`
            : (latest?.wear_kwh ? `${_fmtUtilNum(latest.wear_kwh, 0)} kWh` : fmtPln(latest?.amount || 0)))
        : (isAllUt
            ? fmtPln(latest?.amount || 0)
            : (latest?.wear_m3 ? `${_fmtUtilNum(latest.wear_m3, 0)} m³` : fmtPln(latest?.amount || 0)));
      const latestPlnDisp = (isElec || isEnergy) && latest?.settlement_actual_cost_pln != null ? latest.settlement_actual_cost_pln : latest?.amount;
      const latestSubSpan = latest?.period_start && latest?.period_end && latest?.billing_cycle === "semi_annual"
        ? `Rozl. ${fmtDateOnly(latest.period_start)}–${fmtDateOnly(latest.period_end)}`
        : `Za ${latest?.attributed_month || "—"}`;
      const latestHtml = nextUnpaid
        ? `<div class="kpi-value" style="font-size:18px;color:#fbbf24">⏳ ${fmtPln(nextUnpaid.amount)}</div>
           <div class="kpi-sub">Do zapłaty do <strong>${esc(fmtDateOnly(nextUnpaid.due_date || nextUnpaid.attributed_date))}</strong>${nextUnpaid.period_start ? ` (za ${esc(fmtDateOnly(nextUnpaid.period_start))}–${esc(fmtDateOnly(nextUnpaid.period_end))})` : ""}</div>`
        : (latest
            ? `<div class="kpi-value" style="font-size:18px">${latestVol}${isAllUt ? "" : ` <span style="font-size:13px;font-weight:500;color:var(--text-muted)">(${fmtPln(latestPlnDisp)})</span>`}</div>
               <div class="kpi-sub">${esc(latestSubSpan)} • ${latest.paid_date ? `✅ opł. ${esc(fmtDateOnly(latest.paid_date))}` : (latest.is_paid ? "✅ opłacona" : "⏳ do zapłaty")}</div>`
            : `<div class="kpi-value">—</div><div class="kpi-sub">Brak faktur — podłącz ${isElec ? "Mój TAURON" : "eBOK myORLEN / Mój TAURON"}</div>`);

      const gTot = curByUt.gas || {};
      const eTot = curByUt.electricity || {};
      const wTot = curByUt.water || {};
      const enTotKwh = Number(gTot.wear_kwh || 0) + Number(eTot.wear_kwh || 0);
      const enTotPln = Number(gTot.cost_pln || 0) + Number(eTot.cost_pln || 0);

      let kpi1Html = "";
      let kpi2Html = `<div class="kpi-card util-kpi-card">
          <div class="util-kpi-top">
            <div class="kpi-title">💸 Koszt łączny</div>
            ${_deltaBadgeHtml(del.cost_pln_pct)}
          </div>
          <div class="kpi-value">${fmtPln(cur.cost_pln || 0)}</div>
          <div class="kpi-sub">Śr. ${fmtPln(cur.avg_monthly_pln || 0)}/mies. • ${cur.invoices_count || 0} faktur${prev.cost_pln ? ` (rok temu wsp.: ${fmtPln(prev.cost_pln)})` : ""}</div>
        </div>`;
      let kpi3Html = "";

      if (isAllUt) {
        const shareBits = [];
        if (Number(gTot.cost_pln || 0) > 0) shareBits.push(`🔥 Gaz: ${fmtPln(gTot.cost_pln)}`);
        if (Number(eTot.cost_pln || 0) > 0) shareBits.push(`⚡ Prąd: ${fmtPln(eTot.cost_pln)}`);
        if (Number(wTot.cost_pln || 0) > 0) shareBits.push(`💧 Woda: ${fmtPln(wTot.cost_pln)}`);
        kpi1Html = `<div class="kpi-card util-kpi-card">
            <div class="util-kpi-top">
              <div class="kpi-title">🌐 Koszt wszystkich mediów</div>
              ${_deltaBadgeHtml(del.cost_pln_pct)}
            </div>
            <div class="kpi-value">${fmtPln(cur.cost_pln || 0)}</div>
            <div class="kpi-sub">Śr. ${fmtPln(cur.avg_monthly_pln || 0)}/mies. • ${cur.invoices_count || 0} faktur (${esc(cmpNote)})</div>
          </div>`;
        kpi2Html = `<div class="kpi-card util-kpi-card">
            <div class="util-kpi-top">
              <div class="kpi-title">⚡🔥 Energia (Gaz + Prąd)</div>
              <span class="pill pill-muted" style="font-size:10.5px">${enTotKwh > 0 ? `${_fmtUtilNum(enTotKwh, 0)} kWh` : "kWh"}</span>
            </div>
            <div class="kpi-value">${fmtPln(enTotPln)}</div>
            <div class="kpi-sub">${gTot.wear_kwh ? `🔥 ${_fmtUtilNum(gTot.wear_kwh, 0)} kWh` : ""}${gTot.wear_kwh && eTot.wear_kwh ? " • " : ""}${eTot.wear_kwh ? `⚡ ${_fmtUtilNum(eTot.wear_kwh, 0)} kWh` : "Brak odczytu kWh"}</div>
          </div>`;
        kpi3Html = `<div class="kpi-card util-kpi-card">
            <div class="util-kpi-top">
              <div class="kpi-title">📊 Podział kosztów</div>
            </div>
            <div class="kpi-value" style="font-size:15px;line-height:1.35">${shareBits.length ? shareBits.join("<br>") : "—"}</div>
            <div class="kpi-sub">Dla „Wszystkie” wykres pokazuje zestawienie po koszcie (PLN)</div>
          </div>`;
      } else if (isEnergy) {
        const subSplit = [
          gTot.wear_kwh ? `🔥 Gaz: ${_fmtUtilNum(gTot.wear_kwh, 0)} kWh` : "",
          eTot.wear_kwh ? `⚡ Prąd: ${_fmtUtilNum(eTot.wear_kwh, 0)} kWh` : "",
        ].filter(Boolean).join(" • ");
        kpi1Html = `<div class="kpi-card util-kpi-card">
            <div class="util-kpi-top">
              <div class="kpi-title">⚡🔥 Energia (Gaz + Prąd)</div>
              ${_deltaBadgeHtml(del.wear_kwh_pct)}
            </div>
            <div class="kpi-value">${cur.wear_kwh ? `${_fmtUtilNum(cur.wear_kwh, 0)} kWh` : "—"}</div>
            <div class="kpi-sub">${subSplit || `śr. ${_fmtUtilNum(cur.avg_monthly_kwh, 0)} kWh/mies.`} (${esc(cmpNote)})</div>
          </div>`;
        kpi3Html = `<div class="kpi-card util-kpi-card">
            <div class="util-kpi-top">
              <div class="kpi-title">⚖️ Średnia cena energii</div>
              ${_deltaBadgeHtml(del.unit_price_kwh_pct)}
            </div>
            <div class="kpi-value">${cur.unit_price_kwh != null ? `${_fmtUtilNum(cur.unit_price_kwh, 2)} zł/kWh` : "—"}</div>
            <div class="kpi-sub">${prev.unit_price_kwh != null ? `Rok temu: ${_fmtUtilNum(prev.unit_price_kwh, 2)} zł/kWh` : "Średnia ważona (Gaz + Prąd)"}</div>
          </div>`;
      } else if (isElec) {
        kpi1Html = `<div class="kpi-card util-kpi-card">
            <div class="util-kpi-top">
              <div class="kpi-title">⚡ Zużycie prądu</div>
              ${_deltaBadgeHtml(del.wear_kwh_pct)}
            </div>
            <div class="kpi-value">${cur.wear_kwh ? `${_fmtUtilNum(cur.wear_kwh, 0)} kWh` : "—"}</div>
            <div class="kpi-sub">${cur.avg_monthly_kwh ? `śr. ${_fmtUtilNum(cur.avg_monthly_kwh, 0)} kWh/mies.` : "Brak odczytu kWh"} (${esc(cmpNote)})</div>
          </div>`;
        kpi3Html = `<div class="kpi-card util-kpi-card">
            <div class="util-kpi-top">
              <div class="kpi-title">⚖️ Efektywna cena</div>
              ${_deltaBadgeHtml(del.unit_price_kwh_pct)}
            </div>
            <div class="kpi-value">${cur.unit_price_kwh != null ? `${_fmtUtilNum(cur.unit_price_kwh, 2)} zł/kWh` : "—"}</div>
            <div class="kpi-sub">${prev.unit_price_kwh != null ? `Rok temu: ${_fmtUtilNum(prev.unit_price_kwh, 2)} zł/kWh` : (cur.unit_price_kwh != null ? "Łącznie z dystrybucją i opłatami" : "Brak odczytu kWh")}</div>
          </div>`;
      } else if (isWater) {
        kpi1Html = `<div class="kpi-card util-kpi-card">
            <div class="util-kpi-top">
              <div class="kpi-title">💧 Zużycie wody</div>
              ${_deltaBadgeHtml(del.wear_m3_pct)}
            </div>
            <div class="kpi-value">${cur.wear_m3 ? `${_fmtUtilNum(cur.wear_m3, 1)} m³` : "—"}</div>
            <div class="kpi-sub">śr. ${_fmtUtilNum(cur.avg_monthly_m3, 1)} m³/mies. (${esc(cmpNote)})</div>
          </div>`;
        kpi3Html = `<div class="kpi-card util-kpi-card">
            <div class="util-kpi-top">
              <div class="kpi-title">⚖️ Efektywna cena</div>
              ${_deltaBadgeHtml(del.unit_price_m3_pct)}
            </div>
            <div class="kpi-value">${cur.unit_price_m3 != null ? `${_fmtUtilNum(cur.unit_price_m3, 2)} zł/m³` : "—"}</div>
            <div class="kpi-sub">${prev.unit_price_m3 != null ? `Rok temu: ${_fmtUtilNum(prev.unit_price_m3, 2)} zł/m³` : "Woda i ścieki łącznie"}</div>
          </div>`;
      } else {
        kpi1Html = `<div class="kpi-card util-kpi-card">
            <div class="util-kpi-top">
              <div class="kpi-title">🔥 Zużycie gazu</div>
              ${_deltaBadgeHtml(del.wear_m3_pct)}
            </div>
            <div class="kpi-value">${cur.wear_m3 ? `${_fmtUtilNum(cur.wear_m3, 0)} m³` : "—"}</div>
            <div class="kpi-sub">${cur.wear_kwh ? `${_fmtUtilNum(cur.wear_kwh, 0)} kWh • ` : ""}śr. ${_fmtUtilNum(cur.avg_monthly_m3, 1)} m³/mies. (${esc(cmpNote)})</div>
          </div>`;
        kpi3Html = `<div class="kpi-card util-kpi-card">
            <div class="util-kpi-top">
              <div class="kpi-title">⚖️ Efektywna cena</div>
              ${_deltaBadgeHtml(del.unit_price_m3_pct)}
            </div>
            <div class="kpi-value">${cur.unit_price_m3 != null ? `${_fmtUtilNum(cur.unit_price_m3, 2)} zł/m³` : "—"}</div>
            <div class="kpi-sub">${cur.unit_price_kwh != null ? `${_fmtUtilNum(cur.unit_price_kwh, 3)} zł/kWh` : "Brak odczytu zużycia"}${prev.unit_price_m3 != null ? ` • rok temu: ${_fmtUtilNum(prev.unit_price_m3, 2)} zł/m³` : ""}</div>
          </div>`;
      }

      kpiBox.innerHTML = `
        ${kpi1Html}
        ${kpi2Html}
        ${kpi3Html}
        <div class="kpi-card util-kpi-card">
          <div class="util-kpi-top">
            <div class="kpi-title">${nextUnpaid ? "⏰ Najbliższa płatność" : "📅 Ostatni okres rozl."}</div>
            <span class="pill ${cur.unpaid_count > 0 ? "pill-warn" : "pill-ok"}" style="font-size:10.5px">${cur.unpaid_count > 0 ? `${cur.unpaid_count} nieopł.` : "✅ wszystko opł."}</span>
          </div>
          ${latestHtml}
        </div>
      `;
    }

    // 2. Render Hero YoY Shadow-Bar Chart
    renderUtilitiesShadowChart(data);

    // 3. Render Seasonality & Smart Insights
    renderUtilitiesSeasonalityAndInsights(data);

    // 3b. Render Semi-Annual Settlements vs Forecasts Card (TAURON Jan/Jul billing)
    renderUtilitiesSemiAnnualSettlements(data);

    // 4. Render Detailed Invoices Table
    renderUtilitiesInvoicesTable(data);
  }

  function renderUtilitiesSemiAnnualSettlements(data) {
    const card = $("#util-settlements-card");
    const list = $("#util-settlements-list");
    const cntPill = $("#util-settlements-count-pill");
    if (!card || !list) return;
    const items = Array.isArray(data.semi_annual_settlements) ? data.semi_annual_settlements : [];
    if (!items.length) {
      card.classList.add("hidden");
      return;
    }
    card.classList.remove("hidden");
    const openCnt = items.filter((s) => s.status === "in_progress").length;
    const settledCnt = items.length - openCnt;
    if (cntPill) {
      cntPill.textContent = openCnt > 0
        ? `${settledCnt} rozl. + ${openCnt} w trakcie`
        : `${settledCnt} rozliczeń`;
    }
    const multiMeters = Array.isArray(data.available_meters) && data.available_meters.length > 1;
    list.innerHTML = items
      .map((s) => {
        const spanTxt = s.period_start && s.period_end
          ? `${fmtDateOnly(s.period_start)} – ${fmtDateOnly(s.period_end)}`
          : (s.issue_date ? fmtDateOnly(s.issue_date) : "—");
        const meterTag = multiMeters && s.agreement_number
          ? `<span class="pill pill-muted" style="font-size:10px" title="${esc(s.ppe_number ? `PPE ${s.ppe_number}` : "")}">⚡ ${esc(s.agreement_number)}${s.ppe_number ? ` (…${esc(s.ppe_number.slice(-4))})` : ""}</span>`
          : "";
        const pdfBtn = s.receipt_asset_uri
          ? `<button type="button" class="btn btn-secondary btn-xs" data-exp-receipt-id="${s.expense_id}" data-preview-box="#util-receipt-preview" title="Podgląd faktury PDF">📄 PDF</button>`
          : "";

        if (s.status === "in_progress") {
          const preCnt = Number(s.forecasts_prepaid_count || 0);
          const paidStr = `${s.forecasts_paid_count ?? 0} / ${s.forecasts_count ?? 0} opł.${preCnt > 0 ? ` • ⚡ ${preCnt} do przodu` : ""}`;
          const nextBookBtn = s.next_unpaid_account_id && s.next_unpaid_external_key
            ? ` <button type="button" class="btn btn-secondary btn-xs" style="padding:1px 6px;font-size:10.5px;margin-left:6px" data-book-pending-fc="${esc(s.next_unpaid_external_key)}" data-book-pending-acc="${Number(s.next_unpaid_account_id)}" title="Zaksięguj tę prognozę ręcznie jako opłaconą">💸 Zaksięguj</button>`
            : "";
          const footTxt = s.next_unpaid_due_date
            ? `⏳ Najbliższa nieopłacona prognoza: <strong>${fmtPln(s.next_unpaid_amount_pln)}</strong> do ${esc(fmtDateOnly(s.next_unpaid_due_date))}${nextBookBtn}`
            : `✅ Wszystkie prognozy okresu opłacone${preCnt > 0 ? " (auto-zaksięgowane do przodu)" : ""} — czekamy na rozliczenie (${esc(s.expected_settlement_label || "Sty / Lip")})`;
          const splitBookedSub = (s.forecasts_unpaid_count > 0 && s.forecasts_booked_pln != null)
            ? `<span class="muted-note" style="font-size:11px">✅ zaksięg.: ${fmtPln(s.forecasts_booked_pln)} • ⏳ do zapł.: ${fmtPln(s.forecasts_pending_pln || 0)}</span>`
            : "";
          return `<div class="util-settle-card is-open">
            <div class="util-settle-head">
              <div>
                <div class="util-settle-title">⏳ Bieżące półrocze (prognozy) ${meterTag}</div>
                <div class="muted-note" style="font-size:11.5px">📅 ${esc(spanTxt)}</div>
              </div>
              <span class="pill ${s.forecasts_unpaid_count === 0 ? "pill-ok" : "pill-warn"}" style="font-size:11px">${s.forecasts_unpaid_count === 0 ? "✅ " : ""}W trakcie (${esc(paidStr)})</span>
            </div>
            <div class="util-settle-stats">
              <div class="util-settle-stat">
                <span class="util-settle-lbl">🔮 Suma prognoz (${s.forecasts_count || 0} rat)</span>
                <strong>${fmtPln(s.forecasts_total_pln || 0)}</strong>
                ${s.forecasts_total_kwh != null ? `<span class="muted-note" style="font-size:11px">${_fmtUtilNum(s.forecasts_total_kwh, 0)} kWh${s.unit_price_pln_kwh ? ` • ${_fmtUtilNum(s.unit_price_pln_kwh, 2)} zł/kWh` : ""}</span>` : ""}
                ${splitBookedSub}
              </div>
              <div class="util-settle-stat">
                <span class="util-settle-lbl">⚖️ Kolejne rozliczenie</span>
                <strong>${esc(s.expected_settlement_label || "Styczeń / Lipiec")}</strong>
                <span class="muted-note" style="font-size:11px">Wyrównanie wg odczytu licznika</span>
              </div>
            </div>
            <div class="util-settle-foot">
              <span>${footTxt}</span>
              ${pdfBtn}
            </div>
          </div>`;
        }

        const bal = Number(s.balance_pln || 0);
        const isOver = s.balance_type === "overpayment" || bal < -0.005;
        const isUnder = s.balance_type === "underpayment" || bal > 0.005;
        const cardCls = isOver ? "is-overpay" : (isUnder ? "is-underpay" : "is-balanced");
        const balPill = isOver
          ? `<span class="pill pill-ok" style="font-size:11.5px">✅ Nadpłata ${fmtPln(Math.abs(bal))}</span>`
          : (isUnder
              ? `<span class="pill pill-warn" style="font-size:11.5px">⚠️ Niedopłata +${fmtPln(bal)}</span>`
              : `<span class="pill pill-blue" style="font-size:11.5px">✅ Rozliczone na zero</span>`);
        const accHtml = s.forecast_accuracy_pct != null
          ? `<span class="muted-note" style="font-size:11px">odchylenie: <strong>${s.forecast_accuracy_pct > 0 ? "+" : ""}${_fmtUtilNum(s.forecast_accuracy_pct, 1)}%</strong></span>`
          : "";
        const splitHtml = (s.energy_cost_pln != null || s.distribution_cost_pln != null)
          ? `<div class="util-settle-stat">
               <span class="util-settle-lbl">🔌 Sprzedaż / Dystrybucja</span>
               <strong>${s.energy_cost_pln != null ? fmtPln(s.energy_cost_pln) : "—"} / ${s.distribution_cost_pln != null ? fmtPln(s.distribution_cost_pln) : "—"}</strong>
               ${s.unit_price_pln_kwh ? `<span class="muted-note" style="font-size:11px">efekt. ${_fmtUtilNum(s.unit_price_pln_kwh, 2)} zł/kWh</span>` : ""}
             </div>`
          : "";
        const nextFcHtml = s.next_forecasts_count > 0 && s.next_forecasts_total_pln != null
          ? `<div class="util-settle-stat">
               <span class="util-settle-lbl">📅 Nowe prognozy (${s.next_forecasts_count} rat)</span>
               <strong>${fmtPln(s.next_forecasts_total_pln)}</strong>
               ${s.next_forecasts_total_kwh != null ? `<span class="muted-note" style="font-size:11px">${_fmtUtilNum(s.next_forecasts_total_kwh, 0)} kWh${s.next_forecast_period_start && s.next_forecast_period_end ? ` • ${fmtDateOnly(s.next_forecast_period_start)}–${fmtDateOnly(s.next_forecast_period_end)}` : ""}</span>` : ""}
             </div>`
          : "";

        return `<div class="util-settle-card ${cardCls}">
          <div class="util-settle-head">
            <div>
              <div class="util-settle-title">⚖️ Rozliczenie półroczne ${meterTag}</div>
              <div class="muted-note" style="font-size:11.5px">📅 ${esc(spanTxt)}${s.issue_date ? ` • wyst. ${esc(fmtDateOnly(s.issue_date))}` : ""}</div>
            </div>
            ${balPill}
          </div>
          <div class="util-settle-stats">
            <div class="util-settle-stat">
              <span class="util-settle-lbl">⚡ Rzeczywiste zużycie (6m)</span>
              <strong>${s.actual_cost_pln != null ? fmtPln(s.actual_cost_pln) : "—"}</strong>
              <span class="muted-note" style="font-size:11px">${s.actual_kwh != null ? `${_fmtUtilNum(s.actual_kwh, 0)} kWh` : "brak kWh"}${s.unit_price_pln_kwh && !splitHtml ? ` • ${_fmtUtilNum(s.unit_price_pln_kwh, 2)} zł/kWh` : ""}</span>
            </div>
            <div class="util-settle-stat">
              <span class="util-settle-lbl">🔮 Opłacone prognozy</span>
              <strong>${s.prior_forecast_pln != null ? fmtPln(s.prior_forecast_pln) : "—"}</strong>
              ${s.prior_forecast_kwh != null ? `<span class="muted-note" style="font-size:11px">${_fmtUtilNum(s.prior_forecast_kwh, 0)} kWh</span>` : ""}${accHtml}
            </div>
            ${splitHtml}
            ${nextFcHtml}
          </div>
          <div class="util-settle-foot">
            <span class="muted-note">${esc(s.document_number || "Faktura rozliczeniowa")}${s.is_paid ? " • ✅ rozliczona" : " • ⏳ do zapłaty"}</span>
            ${pdfBtn}
          </div>
        </div>`;
      })
      .join("");
  }

  function renderUtilitiesShadowChart(data) {
    const stage = $("#util-yoy-chart-stage");
    const tooltip = $("#util-yoy-tooltip");
    if (!stage) return;
    if (tooltip) tooltip.classList.add("hidden");

    const metric = utilitiesUiState.metric || "wear_m3";
    const meta = UTIL_METRIC_META[metric] || UTIL_METRIC_META.wear_m3;
    const months = Array.isArray(data.months) ? data.months : [];
    const curSwatch = $("#util-chart-legend .util-leg-cur");
    if (curSwatch) {
      curSwatch.className = `util-leg-swatch util-leg-cur metric-${metric}`;
    }
    const titleEl = $("#util-chart-title");
    if (titleEl) {
      const uLbl = data.utility_meta?.label || "mediów";
      const verb = data.utility_type === "gas"
        ? meta.titleVerb
        : (data.utility_type === "energy" && metric === "wear_kwh"
            ? "zużycia energii (kWh) — Gaz + Prąd"
            : (data.utility_type === "all"
                ? "kosztów (PLN) — Wszystkie media"
                : `${meta.label} — ${uLbl}`));
      titleEl.textContent = `📊 Trend ${verb} — bieżący okres vs cień rok wcześniej`;
    }
    if ($("#util-chart-period-pill")) {
      $("#util-chart-period-pill").textContent = data.period_label || "—";
    }
    const subEl = $("#util-chart-subtitle");
    if (subEl) {
      if (data.has_semi_annual_billing && data.allocation_mode === "period") {
        subEl.textContent = "Półroczne rozliczenia (Styczeń / Lipiec) rozłożono wg rzeczywistego zużycia bez podwójnego liczenia; ukośne paski oznaczają otwarte prognozy przed kolejnym rozliczeniem.";
      } else {
        subEl.textContent = "Najedź na słupek, aby porównać dokładnie rok do roku. Kliknij miesiąc, aby przefiltrować listę faktur poniżej.";
      }
    }
    const hasAnyFcBar = months.some((m) => m.has_forecast || m.has_partial_forecast);
    $("#util-leg-forecast-item")?.classList.toggle("hidden", !hasAnyFcBar);
    $("#btn-util-clear-month")?.classList.toggle("hidden", !utilitiesUiState.selectedMonth);

    const getCur = (m) => Number(m[metric] || 0);
    const getPrev = (m) => {
      if (metric === "wear_m3") return Number(m.prev_wear_m3 || 0);
      if (metric === "wear_kwh") return Number(m.prev_wear_kwh || 0);
      if (metric === "cost_pln") return Number(m.prev_cost_pln || 0);
      if (metric === "unit_price_kwh") return Number(m.prev_unit_price_kwh || 0);
      return Number(m.prev_unit_price_m3 || 0);
    };
    const getYoy = (m) => {
      if (metric === "wear_m3") return m.yoy_m3_pct;
      if (metric === "wear_kwh") return m.yoy_kwh_pct;
      if (metric === "cost_pln") return m.yoy_cost_pct;
      if (metric === "unit_price_kwh") return m.yoy_unit_price_kwh_pct;
      return m.yoy_unit_price_pct;
    };

    const allVals = [];
    const curPosVals = [];
    for (const m of months) {
      const cv = getCur(m);
      const pv = getPrev(m);
      if (cv > 0) {
        allVals.push(cv);
        curPosVals.push(cv);
      }
      if (pv > 0) allVals.push(pv);
    }

    if (!allVals.length) {
      const provHint = data.utility_type === "electricity" ? "<strong>Mój TAURON</strong>" : "<strong>eBOK myORLEN</strong> lub <strong>Mój TAURON</strong>";
      stage.innerHTML = `<div class="alert alert-info">Brak danych do wykreślenia dla wybranego medium i zakresu. Podłącz konto ${provHint} w <strong>Źródła i Integracje → Połączone konta</strong> albo wybierz inny rok.</div>`;
      return;
    }

    const rawMax = Math.max(...allVals, 1);
    // Nice human-rounded chart ceiling
    const mag = Math.pow(10, Math.floor(Math.log10(rawMax)));
    const niceSteps = [1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10];
    const ceilMax = (niceSteps.find((s) => s * mag >= rawMax * 1.12) || 10) * mag;
    const avgVal = curPosVals.length ? curPosVals.reduce((a, b) => a + b, 0) / curPosVals.length : 0;
    const avgPct = ceilMax > 0 ? Math.min(96, Math.max(4, (avgVal / ceilMax) * 100)) : 0;

    const yTicks = [1, 0.75, 0.5, 0.25, 0].map((f) => {
      const v = ceilMax * f;
      const txt = (metric === "unit_price_m3" || metric === "unit_price_kwh")
        ? _fmtUtilNum(v, 2)
        : (v >= 1000 ? `${_fmtUtilNum(v, 0)}` : _fmtUtilNum(v, v < 10 && f > 0 ? 1 : 0));
      return `<span>${txt}</span>`;
    });

    const colsHtml = months
      .map((m, idx) => {
        const cv = getCur(m);
        const pv = getPrev(m);
        const yoy = getYoy(m);
        const cH = cv > 0 ? Math.max(2.5, (cv / ceilMax) * 100) : 0;
        const pH = pv > 0 ? Math.max(2.5, (pv / ceilMax) * 100) : 0;
        const topPct = Math.min(92, Math.max(cH, pH) + 3);
        const selCls = utilitiesUiState.selectedMonth === m.month ? " is-selected" : "";
        let yoyHtml = "";
        if (yoy !== null && yoy !== undefined && months.length <= 14) {
          const n = Number(yoy);
          const sign = n > 0 ? "+" : "";
          const yCls = n <= -1 ? "is-good" : n <= 1 ? "is-neutral" : n <= 15 ? "is-warn" : "is-bad";
          yoyHtml = `<span class="util-col-yoy ${yCls}" style="bottom:${topPct.toFixed(1)}%">${sign}${Math.round(n)}%</span>`;
        }
        const fcCls = m.has_forecast ? " is-forecast" : (m.has_partial_forecast ? " is-partial-forecast" : "");
        return `<div class="util-bar-col${selCls}" data-util-col-idx="${idx}" data-util-month="${esc(m.month)}" tabindex="0" role="button" aria-label="${esc(m.label_full)}">
          <div class="util-bar-slot">
            ${pv > 0 ? `<div class="util-bar-shadow" style="height:${pH.toFixed(2)}%"></div>` : ""}
            ${cv > 0 ? `<div class="util-bar-cur metric-${metric}${fcCls}" style="height:${cH.toFixed(2)}%"></div>` : ""}
            ${yoyHtml}
          </div>
        </div>`;
      })
      .join("");

    const xLabelsHtml = months
      .map((m) => {
        const selCls = utilitiesUiState.selectedMonth === m.month ? " is-selected" : "";
        const lbl = months.length > 12 ? m.label_short_yr : m.label_short;
        const subYr = months.length <= 12 && (m.month_num === 1 || m === months[0]) ? `<span style="font-size:9.5px;opacity:.75">${m.year}</span>` : "";
        const dotCls = m.is_heating_season ? "util-heat-dot" : "util-warm-dot";
        return `<div class="util-x-lbl${selCls}" data-util-month="${esc(m.month)}" title="${esc(m.label_full)} (${m.is_heating_season ? "sezon grzewczy" : "sezon letni"})">
          <strong>${esc(lbl)}</strong>
          ${subYr}
          <span class="${dotCls}"></span>
        </div>`;
      })
      .join("");

    const avgLabel = metric === "cost_pln"
      ? `śr. ${fmtPln(avgVal)}`
      : `śr. ${_fmtUtilNum(avgVal, meta.digits)} ${meta.unit}`;

    stage.innerHTML = `
      <div class="util-chart-canvas${months.length > 14 ? " is-24m" : ""}">
        <div class="util-y-axis">${yTicks.join("")}</div>
        <div class="util-plot-wrap">
          <div class="util-plot-area">
            <div class="util-gridline" style="top:0%"></div>
            <div class="util-gridline" style="top:25%"></div>
            <div class="util-gridline" style="top:50%"></div>
            <div class="util-gridline" style="top:75%"></div>
            ${avgVal > 0 ? `<div class="util-avg-line" style="bottom:${avgPct.toFixed(1)}%"><span class="util-avg-pill">${esc(avgLabel)}</span></div>` : ""}
            ${colsHtml}
          </div>
          <div class="util-x-axis">${xLabelsHtml}</div>
        </div>
      </div>
    `;

    // Wire interactive glassmorphism tooltip + click-to-filter
    const showTipForCol = (colEl) => {
      if (!tooltip) return;
      const idx = Number(colEl.getAttribute("data-util-col-idx"));
      const m = months[idx];
      if (!m) return;
      const fmtDeltaTiny = (p) => {
        if (p === null || p === undefined) return "";
        const n = Number(p);
        const cls = n <= -0.5 ? "color:#34d399" : n <= 0.5 ? "color:#94a3b8" : n <= 15 ? "color:#fbbf24" : "color:#fb7185";
        return ` <span style="${cls};font-weight:700">(${n > 0 ? "+" : ""}${_fmtUtilNum(n, 1)}%)</span>`;
      };
      const utTip = data.utility_type || "gas";
      const byU = m.by_utility || {};
      const statusBadge = m.has_forecast
        ? ' <span class="pill pill-warn" style="font-size:10px">🔮 Prognoza</span>'
        : (m.has_partial_forecast
            ? ' <span class="pill pill-blue" style="font-size:10px">🌗 Zmiana półrocza</span>'
            : (data.has_semi_annual_billing && m.has_actual ? ' <span class="pill pill-ok" style="font-size:10px">✅ Rozliczone</span>' : ""));

      const fmtGasParts = (u) => {
        if (!u) return "";
        const ps = [];
        if (Number(u.wear_m3 || 0) > 0) ps.push(`${_fmtUtilNum(u.wear_m3, 1)} m³`);
        if (Number(u.wear_kwh || 0) > 0) ps.push(`${_fmtUtilNum(u.wear_kwh, 0)} kWh`);
        if (u.cost_pln != null) ps.push(fmtPln(u.cost_pln));
        return ps.join(" / ");
      };
      const fmtElecParts = (u) => {
        if (!u) return "";
        const ps = [];
        if (Number(u.wear_kwh || 0) > 0) ps.push(`${_fmtUtilNum(u.wear_kwh, 0)} kWh`);
        if (u.cost_pln != null) ps.push(fmtPln(u.cost_pln));
        return ps.join(" / ");
      };
      const fmtWaterParts = (u) => {
        if (!u) return "";
        const ps = [];
        if (Number(u.wear_m3 || 0) > 0) ps.push(`${_fmtUtilNum(u.wear_m3, 1)} m³`);
        if (u.cost_pln != null) ps.push(fmtPln(u.cost_pln));
        return ps.join(" / ");
      };
      const fmtEnergyParts = (u) => {
        if (!u) return "";
        const ps = [];
        if (Number(u.wear_kwh || 0) > 0) ps.push(`${_fmtUtilNum(u.wear_kwh, 0)} kWh`);
        if (u.cost_pln != null) ps.push(fmtPln(u.cost_pln));
        return ps.join(" / ");
      };

      let mainGridHtml = "";
      let breakdownHtml = "";

      if (utTip === "gas") {
        mainGridHtml = `
          <span class="util-tt-lbl">🔥 Gaz (m³)</span>
          <span class="util-tt-cur">${m.wear_m3 > 0 ? `${_fmtUtilNum(m.wear_m3, 1)} m³` : "—"}${fmtDeltaTiny(m.yoy_m3_pct)}</span>
          <span class="util-tt-prev">${m.prev_wear_m3 > 0 ? `${_fmtUtilNum(m.prev_wear_m3, 1)} m³` : "—"}</span>

          <span class="util-tt-lbl">🔥 Gaz (kWh)</span>
          <span class="util-tt-cur">${m.wear_kwh > 0 ? `${_fmtUtilNum(m.wear_kwh, 0)} kWh` : "—"}${fmtDeltaTiny(m.yoy_kwh_pct)}</span>
          <span class="util-tt-prev">${m.prev_wear_kwh > 0 ? `${_fmtUtilNum(m.prev_wear_kwh, 0)} kWh` : "—"}</span>

          <span class="util-tt-lbl">💸 Koszt (zł)</span>
          <span class="util-tt-cur">${m.cost_pln > 0 ? fmtPln(m.cost_pln) : "—"}${fmtDeltaTiny(m.yoy_cost_pct)}</span>
          <span class="util-tt-prev">${m.prev_cost_pln > 0 ? fmtPln(m.prev_cost_pln) : "—"}</span>

          <span class="util-tt-lbl">⚖️ Cena / m³</span>
          <span class="util-tt-cur">${m.unit_price_m3 != null ? `${_fmtUtilNum(m.unit_price_m3, 2)} zł` : "—"}${fmtDeltaTiny(m.yoy_unit_price_pct)}</span>
          <span class="util-tt-prev">${m.prev_unit_price_m3 != null ? `${_fmtUtilNum(m.prev_unit_price_m3, 2)} zł` : "—"}</span>

          <span class="util-tt-lbl">⚖️ Cena / kWh</span>
          <span class="util-tt-cur">${m.unit_price_kwh != null ? `${_fmtUtilNum(m.unit_price_kwh, 2)} zł` : "—"}${fmtDeltaTiny(m.yoy_unit_price_kwh_pct)}</span>
          <span class="util-tt-prev">${m.prev_unit_price_kwh != null ? `${_fmtUtilNum(m.prev_unit_price_kwh, 2)} zł` : "—"}</span>
        `;
      } else if (utTip === "electricity") {
        mainGridHtml = `
          <span class="util-tt-lbl">⚡ Prąd (kWh)</span>
          <span class="util-tt-cur">${m.wear_kwh > 0 ? `${_fmtUtilNum(m.wear_kwh, 0)} kWh` : "—"}${fmtDeltaTiny(m.yoy_kwh_pct)}</span>
          <span class="util-tt-prev">${m.prev_wear_kwh > 0 ? `${_fmtUtilNum(m.prev_wear_kwh, 0)} kWh` : "—"}</span>

          <span class="util-tt-lbl">💸 Koszt (zł)</span>
          <span class="util-tt-cur">${m.cost_pln > 0 ? fmtPln(m.cost_pln) : "—"}${fmtDeltaTiny(m.yoy_cost_pct)}</span>
          <span class="util-tt-prev">${m.prev_cost_pln > 0 ? fmtPln(m.prev_cost_pln) : "—"}</span>

          <span class="util-tt-lbl">⚖️ Cena / kWh</span>
          <span class="util-tt-cur">${m.unit_price_kwh != null ? `${_fmtUtilNum(m.unit_price_kwh, 2)} zł` : "—"}${fmtDeltaTiny(m.yoy_unit_price_kwh_pct)}</span>
          <span class="util-tt-prev">${m.prev_unit_price_kwh != null ? `${_fmtUtilNum(m.prev_unit_price_kwh, 2)} zł` : "—"}</span>
        `;
      } else if (utTip === "water") {
        mainGridHtml = `
          <span class="util-tt-lbl">💧 Woda (m³)</span>
          <span class="util-tt-cur">${m.wear_m3 > 0 ? `${_fmtUtilNum(m.wear_m3, 1)} m³` : "—"}${fmtDeltaTiny(m.yoy_m3_pct)}</span>
          <span class="util-tt-prev">${m.prev_wear_m3 > 0 ? `${_fmtUtilNum(m.prev_wear_m3, 1)} m³` : "—"}</span>

          <span class="util-tt-lbl">💸 Koszt (zł)</span>
          <span class="util-tt-cur">${m.cost_pln > 0 ? fmtPln(m.cost_pln) : "—"}${fmtDeltaTiny(m.yoy_cost_pct)}</span>
          <span class="util-tt-prev">${m.prev_cost_pln > 0 ? fmtPln(m.prev_cost_pln) : "—"}</span>

          <span class="util-tt-lbl">⚖️ Cena / m³</span>
          <span class="util-tt-cur">${m.unit_price_m3 != null ? `${_fmtUtilNum(m.unit_price_m3, 2)} zł` : "—"}${fmtDeltaTiny(m.yoy_unit_price_pct)}</span>
          <span class="util-tt-prev">${m.prev_unit_price_m3 != null ? `${_fmtUtilNum(m.prev_unit_price_m3, 2)} zł` : "—"}</span>
        `;
      } else if (utTip === "energy") {
        mainGridHtml = `
          <span class="util-tt-lbl">⚡🔥 Energia (kWh)</span>
          <span class="util-tt-cur">${m.wear_kwh > 0 ? `${_fmtUtilNum(m.wear_kwh, 0)} kWh` : "—"}${fmtDeltaTiny(m.yoy_kwh_pct)}</span>
          <span class="util-tt-prev">${m.prev_wear_kwh > 0 ? `${_fmtUtilNum(m.prev_wear_kwh, 0)} kWh` : "—"}</span>

          <span class="util-tt-lbl">💸 Koszt (zł)</span>
          <span class="util-tt-cur">${m.cost_pln > 0 ? fmtPln(m.cost_pln) : "—"}${fmtDeltaTiny(m.yoy_cost_pct)}</span>
          <span class="util-tt-prev">${m.prev_cost_pln > 0 ? fmtPln(m.prev_cost_pln) : "—"}</span>

          <span class="util-tt-lbl">⚖️ Śr. cena / kWh</span>
          <span class="util-tt-cur">${m.unit_price_kwh != null ? `${_fmtUtilNum(m.unit_price_kwh, 2)} zł` : "—"}${fmtDeltaTiny(m.yoy_unit_price_kwh_pct)}</span>
          <span class="util-tt-prev">${m.prev_unit_price_kwh != null ? `${_fmtUtilNum(m.prev_unit_price_kwh, 2)} zł` : "—"}</span>
        `;
        const subRows = [];
        if (byU.gas) subRows.push(`<div class="util-tt-sub-row"><span>🔥 Gaz</span><strong>${esc(fmtGasParts(byU.gas))}</strong></div>`);
        if (byU.electricity) subRows.push(`<div class="util-tt-sub-row"><span>⚡ Prąd</span><strong>${esc(fmtElecParts(byU.electricity))}</strong></div>`);
        if (subRows.length) {
          breakdownHtml = `<div class="util-tt-sub"><div class="util-tt-sub-title">Składowe energii</div>${subRows.join("")}</div>`;
        }
      } else {
        mainGridHtml = `
          <span class="util-tt-lbl">🌐 Koszt razem</span>
          <span class="util-tt-cur">${m.cost_pln > 0 ? fmtPln(m.cost_pln) : "—"}${fmtDeltaTiny(m.yoy_cost_pct)}</span>
          <span class="util-tt-prev">${m.prev_cost_pln > 0 ? fmtPln(m.prev_cost_pln) : "—"}</span>
        `;
        const subRows = [];
        if (byU.energy && (byU.gas || byU.electricity)) {
          subRows.push(`<div class="util-tt-sub-row"><span>⚡🔥 Energia</span><strong>${esc(fmtEnergyParts(byU.energy))}</strong></div>`);
        }
        if (byU.gas) subRows.push(`<div class="util-tt-sub-row"><span>🔥 Gaz</span><strong>${esc(fmtGasParts(byU.gas))}</strong></div>`);
        if (byU.electricity) subRows.push(`<div class="util-tt-sub-row"><span>⚡ Prąd</span><strong>${esc(fmtElecParts(byU.electricity))}</strong></div>`);
        if (byU.water) subRows.push(`<div class="util-tt-sub-row"><span>💧 Woda</span><strong>${esc(fmtWaterParts(byU.water))}</strong></div>`);
        if (byU.heating) subRows.push(`<div class="util-tt-sub-row"><span>🌡️ Ciepło</span><strong>${fmtPln(byU.heating.cost_pln || 0)}</strong></div>`);
        if (subRows.length) {
          breakdownHtml = `<div class="util-tt-sub"><div class="util-tt-sub-title">Podział wg mediów</div>${subRows.join("")}</div>`;
        }
      }

      tooltip.innerHTML = `
        <div class="util-tt-head">
          <span>${esc(m.label_full)}${statusBadge}</span>
          <span class="muted-note" style="font-size:11px;font-weight:500">vs ${esc(m.prev_label_full)}</span>
        </div>
        <div class="util-tt-grid">${mainGridHtml}</div>
        ${breakdownHtml}
        <div class="muted-note mt-4" style="font-size:10.5px;border-top:1px solid rgba(51,65,85,.5);padding-top:4px">
          Kliknij słupek, aby ${utilitiesUiState.selectedMonth === m.month ? "pokazać wszystkie faktury" : `filtrować faktury za ${m.label_full}`}
        </div>
      `;
      tooltip.classList.remove("hidden");
      const shell = stage.closest(".util-chart-shell");
      if (shell) {
        const sRect = shell.getBoundingClientRect();
        const cRect = colEl.getBoundingClientRect();
        const tRect = tooltip.getBoundingClientRect();
        let left = cRect.left - sRect.left + cRect.width / 2 - tRect.width / 2;
        left = Math.max(8, Math.min(sRect.width - tRect.width - 8, left));
        tooltip.style.left = `${left}px`;
        tooltip.style.top = "6px";
      }
    };

    stage.querySelectorAll(".util-bar-col").forEach((col) => {
      col.addEventListener("mouseenter", () => showTipForCol(col));
      col.addEventListener("focus", () => showTipForCol(col));
      col.addEventListener("click", () => {
        const mk = col.getAttribute("data-util-month") || "";
        utilitiesUiState.selectedMonth = utilitiesUiState.selectedMonth === mk ? "" : mk;
        renderUtilitiesShadowChart(data);
        renderUtilitiesInvoicesTable(data);
      });
    });
    stage.querySelectorAll(".util-x-lbl").forEach((xl) => {
      xl.addEventListener("click", () => {
        const mk = xl.getAttribute("data-util-month") || "";
        utilitiesUiState.selectedMonth = utilitiesUiState.selectedMonth === mk ? "" : mk;
        renderUtilitiesShadowChart(data);
        renderUtilitiesInvoicesTable(data);
      });
    });
    stage.addEventListener("mouseleave", () => {
      if (tooltip) tooltip.classList.add("hidden");
    });
  }

  function renderUtilitiesSeasonalityAndInsights(data) {
    const sBox = $("#util-seasonality-box");
    const iBox = $("#util-insights-box");
    const s = data.seasonality || {};
    if (sBox) {
      const utS = data.utility_type || "gas";
      const isKwhMode = utS === "electricity" || utS === "energy";
      const isCostOnly = utS === "all" || utS === "heating";
      const hCurV = isCostOnly ? (s.heating_cur_pln || 0) : (isKwhMode ? (s.heating_cur_kwh || s.heating_cur_pln || 0) : (s.heating_cur_m3 || 0));
      const hPrevV = isCostOnly ? (s.heating_prev_pln || 0) : (isKwhMode ? (s.heating_prev_kwh || s.heating_prev_pln || 0) : (s.heating_prev_m3 || 0));
      const wCurV = isCostOnly ? (s.warm_cur_pln || 0) : (isKwhMode ? (s.warm_cur_kwh || s.warm_cur_pln || 0) : (s.warm_cur_m3 || 0));
      const wPrevV = isCostOnly ? (s.warm_prev_pln || 0) : (isKwhMode ? (s.warm_prev_kwh || s.warm_prev_pln || 0) : (s.warm_prev_m3 || 0));
      const maxVol = Math.max(hCurV, hPrevV, wCurV, wPrevV, 1);
      if (hCurV + wCurV <= 0 && (s.heating_cur_pln || 0) + (s.warm_cur_pln || 0) <= 0) {
        sBox.innerHTML = `<div class="muted-note">Brak danych sezonowych dla wybranego okresu.</div>`;
      } else {
        const hcPct = Math.min(100, (hCurV / maxVol) * 100);
        const hpPct = Math.min(100, (hPrevV / maxVol) * 100);
        const wcPct = Math.min(100, (wCurV / maxVol) * 100);
        const wpPct = Math.min(100, (wPrevV / maxVol) * 100);
        const useKwh = isKwhMode && ((s.heating_cur_kwh || 0) + (s.warm_cur_kwh || 0) > 0);
        const hLbl = utS === "gas" ? "🔥 Sezon grzewczy (Paź – Kwi)" : "❄️ Okres jesienno-zimowy (Paź – Kwi)";
        const wLbl = utS === "gas" ? "☀️ Sezon letni / baza CWU (Maj – Wrz)" : "☀️ Okres wiosenno-letni (Maj – Wrz)";
        const hValTxt = isCostOnly
          ? `<strong>${fmtPln(s.heating_cur_pln || 0)}</strong>`
          : (useKwh
              ? `<strong>${_fmtUtilNum(s.heating_cur_kwh, 0)} kWh</strong> (${fmtPln(s.heating_cur_pln || 0)}) ${_deltaBadgeHtml(s.heating_yoy_kwh_pct, { suffix: "" })}`
              : (isKwhMode ? `<strong>${fmtPln(s.heating_cur_pln || 0)}</strong>` : `<strong>${_fmtUtilNum(s.heating_cur_m3, 0)} m³</strong> (${fmtPln(s.heating_cur_pln || 0)}) ${_deltaBadgeHtml(s.heating_yoy_m3_pct, { suffix: "" })}`));
        const wValTxt = isCostOnly
          ? `<strong>${fmtPln(s.warm_cur_pln || 0)}</strong>`
          : (useKwh
              ? `<strong>${_fmtUtilNum(s.warm_cur_kwh, 0)} kWh</strong> (${fmtPln(s.warm_cur_pln || 0)}) ${_deltaBadgeHtml(s.warm_yoy_kwh_pct, { suffix: "" })}`
              : (isKwhMode ? `<strong>${fmtPln(s.warm_cur_pln || 0)}</strong>` : `<strong>${_fmtUtilNum(s.warm_cur_m3, 0)} m³</strong> (${fmtPln(s.warm_cur_pln || 0)}) ${_deltaBadgeHtml(s.warm_yoy_m3_pct, { suffix: "" })}`));
        const hPrevTxt = isCostOnly
          ? `Rok wcześniej (wspólne miesiące): ${fmtPln(s.heating_prev_pln || 0)}`
          : (useKwh
              ? `Rok wcześniej (wspólne miesiące): ${_fmtUtilNum(s.heating_prev_kwh, 0)} kWh (${fmtPln(s.heating_prev_pln || 0)})`
              : (isKwhMode ? `Rok wcześniej: ${fmtPln(s.heating_prev_pln || 0)}` : `Rok wcześniej (wspólne miesiące): ${_fmtUtilNum(s.heating_prev_m3, 0)} m³ (${fmtPln(s.heating_prev_pln || 0)})`));
        const wPrevTxt = isCostOnly
          ? `Rok wcześniej (wspólne miesiące): ${fmtPln(s.warm_prev_pln || 0)}`
          : (useKwh
              ? `Śr. letnia: <strong>${_fmtUtilNum(s.warm_avg_monthly_kwh, 0)} kWh/mies.</strong> • rok wcześniej: ${_fmtUtilNum(s.warm_prev_kwh, 0)} kWh (${fmtPln(s.warm_prev_pln || 0)})`
              : (isKwhMode ? `Rok wcześniej: ${fmtPln(s.warm_prev_pln || 0)}` : `Śr. baza letnia: <strong>${_fmtUtilNum(s.warm_avg_monthly_m3, 1)} m³/mies.</strong> • rok wcześniej: ${_fmtUtilNum(s.warm_prev_m3, 0)} m³ (${fmtPln(s.warm_prev_pln || 0)})`));
        sBox.innerHTML = `
          <div class="util-season-row">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;font-size:12.5px">
              <strong>${hLbl}</strong>
              <span>${hValTxt}</span>
            </div>
            <div class="util-season-track" title="Bieżący okres vs rok wcześniej (cień)">
              <div class="util-season-fill-prev" style="width:${hpPct.toFixed(1)}%"></div>
              <div class="util-season-fill-cur" style="width:${hcPct.toFixed(1)}%"></div>
            </div>
            <div class="muted-note" style="font-size:11px">${hPrevTxt}</div>
          </div>
          <div class="util-season-row">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;font-size:12.5px">
              <strong>${wLbl}</strong>
              <span>${wValTxt}</span>
            </div>
            <div class="util-season-track" title="Bieżący okres vs rok wcześniej (cień)">
              <div class="util-season-fill-prev" style="width:${wpPct.toFixed(1)}%"></div>
              <div class="util-season-fill-cur is-warm" style="width:${wcPct.toFixed(1)}%"></div>
            </div>
            <div class="muted-note" style="font-size:11px">${wPrevTxt}</div>
          </div>
        `;
      }
    }

    if (iBox) {
      const ins = Array.isArray(data.insights) ? data.insights : [];
      if (!ins.length) {
        iBox.innerHTML = `<div class="muted-note">Zsynchronizuj min. kilka miesięcy faktur, aby zobaczyć analizę trendu i dekompozycję ceny vs zużycia.</div>`;
      } else {
        iBox.innerHTML = ins
          .map(
            (it) => `<div class="util-insight-item tone-${esc(it.tone || "info")}">
              <span style="font-size:16px;line-height:1.2">${esc(it.icon || "💡")}</span>
              <div><strong>${esc(it.title || "")}</strong><div class="muted-note mt-2" style="color:#cbd5e1">${esc(it.text || "")}</div></div>
            </div>`
          )
          .join("");
      }
    }
  }

  function renderUtilitiesInvoicesTable(data) {
    const tbody = $("#util-invoices-tbody");
    if (!tbody) return;
    const allInvs = Array.isArray(data.invoices) ? data.invoices : [];
    const selM = utilitiesUiState.selectedMonth || "";
    const filtered = selM
      ? allInvs.filter((r) => {
          if (r.attributed_month === selM) return true;
          if (r.period_start && r.period_end) {
            return String(r.period_start).slice(0, 7) <= selM && String(r.period_end).slice(0, 7) >= selM;
          }
          return false;
        })
      : allInvs;

    const badge = $("#util-inv-filter-badge");
    if (badge) {
      if (selM) {
        const mObj = (data.months || []).find((x) => x.month === selM);
        badge.textContent = mObj ? mObj.label_full : selM;
        badge.className = "pill pill-blue";
      } else {
        badge.textContent = "wszystkie okresy";
        badge.className = "pill pill-muted";
      }
    }
    if ($("#util-inv-count-pill")) {
      $("#util-inv-count-pill").textContent = `${filtered.length} faktur`;
    }

    if (!filtered.length) {
      tbody.innerHTML = `<tr><td colspan="7" class="muted-note">${selM ? "Brak faktur przypisanych do tego miesiąca." : "Brak faktur dla wybranego medium."}</td></tr>`;
      return;
    }

    tbody.innerHTML = filtered
      .map((r) => {
        const perTxt = r.period_start && r.period_end
          ? (r.period_start === r.period_end
              ? fmtDateOnly(r.period_start)
              : `${fmtDateOnly(r.period_start)} – ${fmtDateOnly(r.period_end)}`)
          : fmtDateOnly(r.attributed_date);
        const isSemiSettle = r.billing_role === "settlement" && (r.billing_cycle === "semi_annual" || r.settlement_actual_cost_pln != null);
        const isOverpay = Number(r.amount || 0) < -0.004;
        const typeCls = r.is_interest_note
          ? "pill-muted"
          : (r.is_forecast ? "pill-warn" : (isOverpay ? "pill-ok" : "pill-blue"));
        let roleLbl = r.kind_label || "Faktura";
        if (isSemiSettle) {
          roleLbl = isOverpay ? "⚖️ Rozliczenie (nadpłata)" : (Number(r.amount || 0) > 0.004 ? "⚖️ Rozliczenie (wyrównanie)" : "⚖️ Rozliczenie półroczne");
        } else if (r.is_forecast && r.installment_index) {
          roleLbl = `🔮 Prognoza ${r.installment_index}${r.installments_total ? `/${r.installments_total}` : ""}`;
        }
        const reconciledNote = r.reconciled_by_settlement
          ? `<div class="muted-note" style="font-size:10.5px;margin-top:2px" title="Ta prognoza została już rozliczona w późniejszej fakturze półrocznej i nie jest liczona podwójnie na wykresie">✓ ujęta w rozliczeniu 6m</div>`
          : (r.is_pending_unbooked
              ? `<div class="muted-note" style="font-size:10.5px;margin-top:2px">⏳ niezaksięgowana — zaksięguje się automatycznie po opłaceniu</div>`
              : "");
        const prepaidBadge = r.prepaid_in_advance
          ? ' <span class="pill pill-ok" style="font-size:10px;padding:1px 5px" title="Prognoza opłacona z góry i automatycznie zaksięgowana">⚡ Do przodu</span>'
          : "";
        const paidHtml = r.is_paid
          ? `<span class="pill pill-ok" style="font-size:11px">✅ ${r.paid_date ? esc(fmtDateOnly(r.paid_date)) : (isOverpay ? "Rozliczona" : (r.prepaid_in_advance ? "Opłacona do przodu" : "Opłacona"))}</span>${r.due_date ? `<div class="muted-note" style="font-size:10.5px;margin-top:2px">termin: ${esc(fmtDateOnly(r.due_date))}</div>` : ""}`
          : `<span class="pill pill-warn" style="font-size:11px">⏳ ${r.is_pending_unbooked ? "Oczekuje" : "Do zapłaty"}</span>${r.due_date ? `<div class="muted-note" style="font-size:10.5px;margin-top:2px">termin: ${esc(fmtDateOnly(r.due_date))}</div>` : ""}`;
        let wearHtml = `<span class="muted-note">—</span>`;
        if (isSemiSettle && r.settlement_actual_kwh != null) {
          const dltKwh = r.wear_kwh != null && Math.abs(Number(r.wear_kwh) - Number(r.settlement_actual_kwh)) > 0.5
            ? `<div class="muted-note" style="font-size:10.5px">różn. vs prog.: ${Number(r.wear_kwh) > 0 ? "+" : ""}${_fmtUtilNum(r.wear_kwh, 0)} kWh</div>`
            : "";
          wearHtml = `<strong>${_fmtUtilNum(r.settlement_actual_kwh, 0)} kWh</strong> <span class="muted-note" style="font-size:10.5px">(6m)</span>${dltKwh}`;
        } else if (r.wear_m3) {
          wearHtml = `<strong>${_fmtUtilNum(r.wear_m3, 1)} m³</strong>${r.wear_kwh ? `<div class="muted-note" style="font-size:11px">${_fmtUtilNum(r.wear_kwh, 0)} kWh</div>` : ""}`;
        } else if (r.wear_kwh) {
          wearHtml = `<strong>${_fmtUtilNum(r.wear_kwh, 0)} kWh</strong>`;
        }
        const mainAmtHtml = isOverpay
          ? `<strong class="exp-amt-credit">${fmtPln(r.amount, r.currency)}</strong>`
          : `<strong>${fmtPln(r.amount, r.currency)}</strong>`;
        let priceSub = "";
        if (isSemiSettle && r.settlement_actual_cost_pln != null) {
          priceSub = `<div class="muted-note" style="font-size:10.5px">6m rzecz.: ${fmtPln(r.settlement_actual_cost_pln, r.currency)}${r.unit_price_pln_kwh ? ` • ${_fmtUtilNum(r.unit_price_pln_kwh, 2)} zł/kWh` : ""}</div>`;
        } else if (r.unit_price_pln_m3) {
          priceSub = `<div class="muted-note" style="font-size:11px">${_fmtUtilNum(r.unit_price_pln_m3, 2)} zł/m³</div>`;
        } else if (r.unit_price_pln_kwh) {
          priceSub = `<div class="muted-note" style="font-size:11px">${_fmtUtilNum(r.unit_price_pln_kwh, 2)} zł/kWh</div>`;
        }
        const priceHtml = `${mainAmtHtml}${priceSub}`;
        const pdfBtn = r.receipt_asset_uri && r.expense_id
          ? `<button type="button" class="btn btn-secondary btn-sm" data-exp-receipt-id="${r.expense_id}" data-preview-box="#util-receipt-preview" title="Podgląd oryginału PDF/JSON faktury">📄</button>`
          : "";
        const actionBtns = r.is_pending_unbooked
          ? `<button type="button" class="btn btn-primary btn-xs" data-book-pending-fc="${esc(r.external_key || "")}" data-book-pending-acc="${Number(r.account_id || 0)}" data-book-pending-doc="${esc(r.document_number || "")}" title="Zaksięguj tę prognozę jako opłaconą (opłacone w portalu księgują się automatycznie)">💸 Zaksięguj</button>`
          : `${pdfBtn}<button type="button" class="btn btn-secondary btn-sm" data-exp-edit="${r.expense_id}" title="Edytuj wydatek / fakturę">✏️</button>`;
        return `<tr style="${r.reconciled_by_settlement ? "opacity:.74" : (r.is_pending_unbooked ? "opacity:.86" : "")}">
          <td style="white-space:nowrap">
            <div><span class="pill pill-purple" style="font-size:11px">${esc(r.attributed_month || "—")}</span></div>
            <div class="muted-note" style="font-size:11px;margin-top:2px">${esc(perTxt)}</div>
          </td>
          <td>
            <div style="font-weight:600">${esc(r.document_number || r.title)}</div>
            <div class="mt-2"><span class="pill ${typeCls}" style="font-size:10.5px">${esc(roleLbl)}</span>${prepaidBadge}${r.agreement_number ? ` <span class="muted-note" style="font-size:10.5px">${esc(r.agreement_number)}</span>` : ""}</div>
            ${reconciledNote}
          </td>
          <td style="white-space:nowrap">${r.issue_date ? esc(fmtDateOnly(r.issue_date)) : '<span class="muted-note">—</span>'}</td>
          <td style="white-space:nowrap">${paidHtml}</td>
          <td style="white-space:nowrap">${wearHtml}</td>
          <td style="white-space:nowrap">${priceHtml}</td>
          <td style="white-space:nowrap">
            <div class="btn-row" style="gap:4px">
              ${actionBtns}
            </div>
          </td>
        </tr>`;
      })
      .join("");
  }

  // =========================================================================
  // 2b. VEHICLES SUBTAB (#subpanel-expenses-vehicles)
  // =========================================================================

  const VEH_EXP_CHUNK = 40;
  let vehicleExpensesRowsCache = [];
  let vehicleExpensesRenderLimit = VEH_EXP_CHUNK;
  let vehicleExpensesSort = { dataColIndex: -1, dir: "" };

  function buildVehiclesFilterQuery() {
    const qs = new URLSearchParams();
    const vid = $("#veh-filter-vehicle")?.value || "all";
    const vtype = $("#veh-filter-type")?.value || "all";
    const payer = $("#veh-filter-payer")?.value || "all";
    const sc = $("#veh-filter-scope")?.value || "";
    if (vid && vid !== "all") qs.set("vehicle_id", vid);
    if (vtype && vtype !== "all") qs.set("vehicle_expense_type", vtype);
    if (payer && payer !== "all") qs.set("paid_by", payer);
    if (sc) qs.set("scope", sc);
    return qs;
  }

  async function loadVehiclesPanel() {
    const qs = buildVehiclesFilterQuery();
    try {
      const data = await apiJson(`/api/expenses/vehicles?${qs.toString()}`);
      vehiclesCache = data;
      document.querySelectorAll(".ledger-vault-opt").forEach((el) => {
        el.hidden = !data.debug_mode;
      });
      syncVehicleSelectOptions(data.vehicles || []);
      renderVehiclesGarage(data.vehicles || []);
      vehicleExpensesRowsCache = Array.isArray(data.expenses) ? data.expenses : [];
      vehicleExpensesRenderLimit = VEH_EXP_CHUNK;
      _paintVehicleExpensesChunk();
      renderVehiclesRecurringList(data.recurring || []);
    } catch (err) {
      const grid = $("#vehicles-garage-grid");
      if (grid) grid.innerHTML = `<div class="alert alert-err">Błąd ładowania pojazdów: ${esc(err.message)}</div>`;
    }
  }

  function _deadlinePillHtml(label, dateIso, daysLeft) {
    if (!dateIso) return `<span class="pill pill-muted">${esc(label)}: brak daty</span>`;
    const cls = daysLeft != null && daysLeft < 0 ? "pill-err" : daysLeft != null && daysLeft <= 30 ? "pill-warn" : "pill-ok";
    const sub =
      daysLeft == null
        ? ""
        : daysLeft < 0
        ? ` (${Math.abs(daysLeft)}d po terminie!)`
        : daysLeft === 0
        ? " (dzisiaj!)"
        : ` (za ${daysLeft}d)`;
    return `<span class="pill ${cls}">${esc(label)}: <strong>${esc(fmtDateOnly(dateIso))}</strong>${esc(sub)}</span>`;
  }

  function renderVehiclesGarage(vehicles) {
    const grid = $("#vehicles-garage-grid");
    if (!grid) return;
    if (!vehicles.length) {
      grid.innerHTML = `<div class="alert alert-info" style="grid-column:1/-1;margin:0">
        🚗 <strong>Garaż jest pusty.</strong> Dodaj swój samochód lub motocykl przyciskiem <strong>➕ Dodaj pojazd</strong>, aby śledzić paliwo, średnie spalanie, serwis oraz terminy OC/AC i przeglądów technicznych.
      </div>`;
      return;
    }
    grid.innerHTML = vehicles
      .map((v) => {
        const ico = VEH_TYPE_ICONS[v.vehicle_type] || "🚗";
        const subMeta = [v.make, v.model, v.year].filter(Boolean).join(" ");
        const plateHtml = v.license_plate ? `<span class="pill pill-blue" style="font-size:11px;font-family:monospace">${esc(v.license_plate)}</span>` : "";
        const odoHtml = v.current_odometer_km != null ? `<span class="pill pill-muted">🛣️ ${Number(v.current_odometer_km).toLocaleString("pl-PL")} km</span>` : "";
        const l100Html = v.avg_consumption_l_100km != null ? `<span class="pill pill-ok" title="Średnie spalanie obliczone z tankowań z przebiegiem">⛽ ${Number(v.avg_consumption_l_100km).toFixed(1)} L/100km</span>` : "";
        const litersHtml = v.total_fuel_liters > 0 ? `<span class="pill pill-muted">${Number(v.total_fuel_liters).toFixed(1)} L${v.avg_price_per_liter ? ` (śr. ${Number(v.avg_price_per_liter).toFixed(2)} zł/L)` : ""}</span>` : "";
        const splitParts = [];
        if (v.fuel_spent_pln > 0) splitParts.push(`⛽ ${fmtPln(v.fuel_spent_pln)}`);
        if (v.service_spent_pln > 0) splitParts.push(`🔧 ${fmtPln(v.service_spent_pln)}`);
        if (v.insurance_spent_pln > 0) splitParts.push(`🛡️ ${fmtPln(v.insurance_spent_pln)}`);
        if (v.other_spent_pln > 0) splitParts.push(`Inne: ${fmtPln(v.other_spent_pln)}`);
        return `<div class="vehicle-card" data-veh-card-id="${v.vehicle_id}">
          <div class="vehicle-card-head">
            <div>
              <div class="vehicle-card-title">${ico} ${esc(v.name)} ${plateHtml}</div>
              <div class="muted-note" style="font-size:11.5px;margin-top:2px">${esc(subMeta || v.vehicle_type_label || "Pojazd")} • ${esc(v.fuel_type || "PB95")} • ${esc(benLbl(v.owner_id, v.owner_label))}</div>
            </div>
            <div style="text-align:right">
              <div style="font-weight:700;font-size:15px">${fmtPln(v.total_spent_pln)}</div>
              <div class="muted-note" style="font-size:11px">${v.expenses_count || 0} wpisów</div>
            </div>
          </div>
          <div class="vehicle-card-stats">
            ${odoHtml}
            ${l100Html}
            ${litersHtml}
          </div>
          ${splitParts.length ? `<div class="muted-note" style="font-size:11.5px">${esc(splitParts.join(" • "))}</div>` : ""}
          <div class="vehicle-card-deadlines">
            ${_deadlinePillHtml("🛡️ OC/AC", v.insurance_valid_until, v.insurance_days_left)}
            ${_deadlinePillHtml("📋 Przegląd", v.inspection_valid_until, v.inspection_days_left)}
          </div>
          ${v.notes ? `<div class="muted-note" style="font-size:11.5px">📝 ${esc(v.notes)}</div>` : ""}
          <div class="vehicle-card-actions">
            <button type="button" class="btn btn-primary btn-xs" data-veh-add-cost="${v.vehicle_id}">➕ Dodaj koszt</button>
            <button type="button" class="btn btn-secondary btn-xs" data-veh-filter-btn="${v.vehicle_id}">🔎 Wydatki</button>
            <button type="button" class="btn btn-secondary btn-xs" data-veh-edit="${v.vehicle_id}">✏️ Edytuj</button>
            <button type="button" class="btn btn-danger btn-xs" data-veh-del="${v.vehicle_id}" style="margin-left:auto">🗑️</button>
          </div>
        </div>`;
      })
      .join("");
  }

  function _renderVehiclesSummary(matched, totalLoaded) {
    const box = $("#exp-vehicles-filter-summary");
    if (!box) return;
    const rows = Array.isArray(matched) ? matched : [];
    if (!rows.length) {
      box.innerHTML = `<span class="exp-single-stat"><span class="exp-single-stat-lbl">🚗 Kosztów pojazdu:</span><strong>0</strong></span>
        <span class="exp-single-stat exp-single-stat-primary"><span class="exp-single-stat-lbl">💰 Suma:</span><strong>${fmtPln(0)}</strong></span>
        <span class="muted-note" style="font-size:11.5px">Brak pasujących wydatków na pojazdy.</span>`;
      return;
    }
    let sumPln = 0;
    let fuelPln = 0;
    let fuelLiters = 0;
    const byType = new Map();
    const byPayer = new Map();
    for (const ex of rows) {
      const amt = Number(ex.amount || 0);
      sumPln += amt;
      const vt = ex.vehicle_expense_type || "other";
      byType.set(vt, (byType.get(vt) || 0) + amt);
      if (vt === "fuel") fuelPln += amt;
      if (ex.fuel_liters != null && Number(ex.fuel_liters) > 0) fuelLiters += Number(ex.fuel_liters);
      for (const sh of _expensePayerShares(ex)) {
        const pb = sh.payer || "inne";
        byPayer.set(pb, (byPayer.get(pb) || 0) + sh.amount);
      }
    }
    const avgL = fuelLiters > 0 && fuelPln > 0 ? ` (śr. ${(fuelPln / fuelLiters).toFixed(2)} zł/L)` : "";
    const typePills = Array.from(byType.entries())
      .sort((a, b) => b[1] - a[1])
      .slice(0, 4)
      .map(([k, v]) => `<span class="pill pill-muted" style="font-size:11.5px">${esc(VEH_EXP_LABELS[k] || k)}: <strong>${fmtPln(v)}</strong></span>`)
      .join("");
    const payerPills = Array.from(byPayer.entries())
      .sort((a, b) => b[1] - a[1])
      .map(([pb, v]) => `<span class="pill pill-blue" style="font-size:11.5px">👤 ${esc(payerLbl(pb))}: <strong>${fmtPln(v)}</strong></span>`)
      .join("");
    const countNote = totalLoaded > rows.length ? ` <span class="exp-single-stat-lbl">/ ${totalLoaded}</span>` : "";
    box.innerHTML = `
      <span class="exp-single-stat exp-single-stat-primary"><span class="exp-single-stat-lbl">💰 Łącznie:</span><strong>${fmtPln(sumPln)}</strong></span>
      <span class="exp-single-stat"><span class="exp-single-stat-lbl">🚗 Wpisów:</span><strong>${rows.length}</strong>${countNote}</span>
      ${fuelLiters > 0 ? `<span class="exp-single-stat"><span class="exp-single-stat-lbl">⛽ Paliwo:</span><strong>${fuelLiters.toFixed(1)} L</strong><span class="exp-single-stat-lbl">${esc(avgL)}</span></span>` : ""}
      <span class="exp-single-stats-payers">${payerPills}${typePills}</span>
    `;
  }

  function _vehicleExpenseRowHtml(ex) {
    const hasItems = Array.isArray(ex.items) && ex.items.length > 0;
    const recBtn = ex.receipt_asset_uri || hasItems
      ? `<button type="button" class="btn btn-secondary btn-sm" data-exp-receipt-id="${ex.expense_id}" data-preview-box="#exp-vehicles-receipt-preview" title="Podgląd dokumentu / paragonu">📄</button>`
      : "";
    const vehBadge = ex.vehicle_name
      ? `<span class="pill pill-warn" style="font-size:10.5px;padding:1px 6px">${VEH_TYPE_ICONS[ex.vehicle_type] || "🚗"} ${esc(ex.vehicle_name)}</span>`
      : '<span class="pill pill-muted" style="font-size:10.5px;padding:1px 6px">🚗 Bez pojazdu</span>';
    const typeLbl = VEH_EXP_LABELS[ex.vehicle_expense_type] || "🚗 Inne";
    const metaBits = [];
    if (ex.fuel_liters != null) {
      const ppl = Number(ex.fuel_liters) > 0 ? ` (${(Number(ex.amount || 0) / Number(ex.fuel_liters)).toFixed(2)} zł/L)` : "";
      metaBits.push(`⛽ ${Number(ex.fuel_liters).toFixed(2)} L${ppl}`);
    }
    if (ex.odometer_km != null) metaBits.push(`🛣️ ${Number(ex.odometer_km).toLocaleString("pl-PL")} km`);
    if (ex.valid_until) metaBits.push(`📅 ważne do ${fmtDateOnly(ex.valid_until)}`);
    const docLbl = DOC_TYPE_LABELS[ex.document_type] || SOURCE_LABELS[ex.source] || "✍️ Ręczny";
    return `<tr data-exp-id="${ex.expense_id}">
      <td style="white-space:nowrap" data-sort-value="${esc(ex.expense_date || "")}">${esc(fmtDateOnly(ex.expense_date))}</td>
      <td>
        <div>${vehBadge} <strong style="margin-left:4px">${esc(ex.title)}</strong>${ex.document_number ? ` <span class="pill pill-muted" style="font-size:10px;padding:1px 5px">${esc(ex.document_number)}</span>` : ""}</div>
        ${ex.merchant ? `<div class="muted-note" style="font-size:11px">🏪 ${esc(ex.merchant)}</div>` : ""}
        ${ex.notes ? `<div class="muted-note" style="font-size:11px">${esc(ex.notes)}</div>` : ""}
      </td>
      <td style="white-space:nowrap"><span class="pill pill-blue">${esc(typeLbl)}</span></td>
      <td style="white-space:nowrap">
        <strong>${fmtPln(ex.amount, ex.currency)}</strong>
        ${metaBits.length ? `<div class="muted-note" style="font-size:11px;margin-top:2px">${esc(metaBits.join(" • "))}</div>` : ""}
      </td>
      <td style="white-space:nowrap">
        ${payerBadgeHtml(ex)}
        <span class="muted-note" style="margin:0 2px">→</span>
        <span class="pill pill-purple">${esc(benLbl(ex.beneficiary, ex.beneficiary_label))}</span>
      </td>
      <td>${scopePillHtml(ex.scope)}<div class="muted-note" style="font-size:11px;margin-top:2px">${esc(docLbl)}</div></td>
      <td style="white-space:nowrap">
        <div class="btn-row" style="gap:4px">
          ${recBtn}
          <button type="button" class="btn btn-secondary btn-sm" data-exp-edit="${ex.expense_id}" title="Edytuj koszt pojazdu">✏️</button>
          <button type="button" class="btn btn-danger btn-sm" data-exp-del="${ex.expense_id}" title="Usuń">🗑️</button>
        </div>
      </td>
    </tr>`;
  }

  function _paintVehicleExpensesChunk() {
    const tbody = $("#expenses-vehicles-tbody");
    if (!tbody) return;
    const footer = _ensureLazyFooterAfterTable(tbody, "exp-vehicles-lazy-footer");
    const uniHandle = window.AlfredListKit?.getEnhanced?.("expenses-vehicles-tbody");
    const f = uniHandle?.getFilter ? uniHandle.getFilter() : { query: "", dateFrom: "", dateTo: "" };
    const q = (f.query || "").trim().toLowerCase();
    const allRows = vehicleExpensesRowsCache || [];
    const matched = allRows.filter((ex) => {
      if (q) {
        const hay = `${ex.title || ""} ${ex.merchant || ""} ${ex.vehicle_name || ""} ${ex.vehicle_expense_type || ""} ${VEH_EXP_LABELS[ex.vehicle_expense_type] || ""} ${ex.document_number || ""} ${ex.notes || ""} ${_payerSearchTokens(ex)} ${ex.expense_date || ""} ${ex.expense_date ? fmtDateOnly(ex.expense_date) : ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      if (f.dateFrom || f.dateTo) {
        const ms = window.AlfredListKit?.parseAnyDateMs ? window.AlfredListKit.parseAnyDateMs(ex.expense_date || "") : null;
        if (window.AlfredListKit?.matchesDateFilter && !window.AlfredListKit.matchesDateFilter(ms, f.dateFrom, f.dateTo)) {
          return false;
        }
      }
      return true;
    });

    _renderVehiclesSummary(matched, allRows.length);

    if (vehicleExpensesSort.dir && vehicleExpensesSort.dataColIndex >= 0) {
      const col = vehicleExpensesSort.dataColIndex;
      const mul = vehicleExpensesSort.dir === "desc" ? -1 : 1;
      const strCmp = (a, b) => String(a || "").localeCompare(String(b || ""), "pl", { numeric: true, sensitivity: "base" }) * mul;
      matched.sort((a, b) => {
        if (col === 0) return strCmp(a.expense_date || "", b.expense_date || "");
        if (col === 1) return strCmp(`${a.vehicle_name || ""} ${a.title || ""}`, `${b.vehicle_name || ""} ${b.title || ""}`);
        if (col === 2) return strCmp(VEH_EXP_LABELS[a.vehicle_expense_type] || "", VEH_EXP_LABELS[b.vehicle_expense_type] || "");
        if (col === 3) return ((Number(a.amount || 0) - Number(b.amount || 0)) * mul);
        if (col === 4) return strCmp(payerLbl(a.paid_by), payerLbl(b.paid_by));
        if (col === 5) return strCmp(`${a.document_type || ""} ${a.scope || ""}`, `${b.document_type || ""} ${b.scope || ""}`);
        return 0;
      });
    }

    if (!matched.length) {
      tbody.innerHTML = `<tr><td colspan="7" class="muted-note">Brak wydatków na pojazdy spełniających filtry. Dodaj tankowanie, serwis lub polisę w „➕ Dodaj wydatek / Skan”.</td></tr>`;
      if (footer) footer.classList.add("hidden");
      if (uniHandle?.setExternalCount) uniHandle.setExternalCount(0, 0, allRows.length);
      return;
    }

    const slice = matched.slice(0, vehicleExpensesRenderLimit);
    tbody.innerHTML = slice.map(_vehicleExpenseRowHtml).join("");
    if (uniHandle?.setExternalCount) uniHandle.setExternalCount(slice.length, matched.length, allRows.length);
    if (footer) {
      const rem = Math.max(0, matched.length - slice.length);
      if (rem > 0) {
        footer.classList.remove("hidden");
        footer.innerHTML = `<span class="muted-note">Wyświetlono ${slice.length} z ${matched.length} kosztów pojazdów</span>
          <button type="button" class="btn btn-secondary btn-xs" id="btn-exp-veh-more">⬇ Załaduj kolejne ${Math.min(VEH_EXP_CHUNK, rem)}</button>`;
        $("#btn-exp-veh-more")?.addEventListener("click", () => {
          vehicleExpensesRenderLimit += VEH_EXP_CHUNK;
          _paintVehicleExpensesChunk();
        });
      } else {
        footer.classList.add("hidden");
      }
    }
  }

  function renderVehiclesRecurringList(recurring) {
    const card = $("#vehicles-recurring-card");
    const list = $("#vehicles-recurring-list");
    if (!card || !list) return;
    if (!recurring || !recurring.length) {
      card.classList.add("hidden");
      return;
    }
    card.classList.remove("hidden");
    list.innerHTML = recurring
      .map((r) => `<div class="kv-row">
        <span><strong>${esc(r.title)}</strong>${r.vehicle_name ? ` <span class="pill pill-warn" style="font-size:10.5px">🚗 ${esc(r.vehicle_name)}</span>` : ""} ${payerBadgeHtml(r)} <span class="pill pill-muted">${esc(CADENCE_LABELS[r.cadence] || r.cadence)} • termin ${esc(fmtDateOnly(r.next_due_date))}</span></span>
        <span><strong>${fmtPln(r.amount, r.currency)}</strong> <button type="button" class="btn btn-secondary btn-xs" data-rec-log-now="${r.recurring_id}" style="margin-left:6px">💸 Zaksięguj</button></span>
      </div>`)
      .join("");
  }

  function openVehicleEditModal(vehicleId = null) {
    const v = vehicleId ? (vehiclesCache?.vehicles || expensesCache?.vehicles || []).find((x) => x.vehicle_id === Number(vehicleId)) : null;
    $("#veh-edit-id").value = v ? String(v.vehicle_id) : "";
    $("#veh-edit-name").value = v?.name || "";
    $("#veh-edit-type").value = v?.vehicle_type || "car";
    $("#veh-edit-make").value = v?.make || "";
    $("#veh-edit-model").value = v?.model || "";
    $("#veh-edit-year").value = v?.year != null ? String(v.year) : "";
    $("#veh-edit-plate").value = v?.license_plate || "";
    $("#veh-edit-fuel").value = v?.fuel_type || "PB95";
    $("#veh-edit-odometer").value = v?.current_odometer_km != null ? String(v.current_odometer_km) : "";
    $("#veh-edit-insurance-until").value = v?.insurance_valid_until || "";
    $("#veh-edit-inspection-until").value = v?.inspection_valid_until || "";
    $("#veh-edit-owner").value = v?.owner_id || "wspolne";
    $("#veh-edit-scope").value = v?.scope || "HOUSEHOLD";
    $("#veh-edit-vin").value = v?.vin || "";
    $("#veh-edit-notes").value = v?.notes || "";
    $("#veh-edit-modal-title").textContent = v ? `✏️ Edycja pojazdu: ${v.name}` : "🚗 Dodaj pojazd (samochód / motocykl)";
    $("#vehicle-edit-modal")?.classList.remove("hidden");
    setTimeout(() => $("#veh-edit-name")?.focus(), 40);
  }

  function applyScanSuggestionToForm(sug, targetModeOverride = null) {
    if (!sug) return;
    const sec = sug.expense_section || "purchases";
    const mode = targetModeOverride || (sec === "vehicles" ? "vehicles" : sec === "bills" ? "bill_onetime" : "purchases");
    setAddExpenseMode(mode, { keepDefaults: true, vehicleId: sug.vehicle_id });

    if (mode === "bill_recurring") {
      if ($("#rec-add-title")) $("#rec-add-title").value = sug.title || "";
      if ($("#rec-add-amount")) $("#rec-add-amount").value = sug.amount != null ? String(sug.amount) : "";
      if ($("#rec-add-currency") && sug.currency) $("#rec-add-currency").value = sug.currency;
      if ($("#rec-add-cat") && sug.category) $("#rec-add-cat").value = sug.category;
      if ($("#rec-add-merchant")) $("#rec-add-merchant").value = sug.merchant || "";
      if ($("#rec-add-cadence") && sug.suggested_cadence) $("#rec-add-cadence").value = sug.suggested_cadence;
      if ($("#rec-add-due-date")) $("#rec-add-due-date").value = sug.due_date || sug.expense_date || todayIso();
      if ($("#rec-add-payer") && sug.paid_by) $("#rec-add-payer").value = sug.paid_by;
      if ($("#rec-add-ben") && sug.beneficiary) $("#rec-add-ben").value = sug.beneficiary;
      if ($("#rec-add-scope") && sug.scope) $("#rec-add-scope").value = sug.scope;
      if ($("#rec-add-vehicle-id") && sug.vehicle_id) $("#rec-add-vehicle-id").value = String(sug.vehicle_id);
      if ($("#rec-add-notes")) $("#rec-add-notes").value = sug.notes || "";
      payerSplitControllers.recAdd?.syncExternal?.();
      return;
    }

    if ($("#exp-add-title")) $("#exp-add-title").value = sug.title || "";
    if ($("#exp-add-amount")) $("#exp-add-amount").value = sug.amount != null ? String(sug.amount) : "";
    if ($("#exp-add-currency") && sug.currency) $("#exp-add-currency").value = sug.currency;
    if ($("#exp-add-cat") && sug.category) $("#exp-add-cat").value = sug.category;
    if ($("#exp-add-merchant")) $("#exp-add-merchant").value = sug.merchant || "";
    if ($("#exp-add-doc-type") && sug.document_type) $("#exp-add-doc-type").value = sug.document_type;
    if ($("#exp-add-doc-number")) $("#exp-add-doc-number").value = sug.document_number || "";
    if ($("#exp-add-payer") && sug.paid_by) $("#exp-add-payer").value = sug.paid_by;
    if ($("#exp-add-ben") && sug.beneficiary) $("#exp-add-ben").value = sug.beneficiary;
    if ($("#exp-add-date") && sug.expense_date) $("#exp-add-date").value = sug.expense_date;
    if ($("#exp-add-scope") && sug.scope) $("#exp-add-scope").value = sug.scope;
    if ($("#exp-add-notes")) $("#exp-add-notes").value = sug.notes || "";
    if ($("#exp-add-receipt-uri")) $("#exp-add-receipt-uri").value = sug.receipt_asset_uri || "";
    if ($("#exp-add-vehicle-id")) $("#exp-add-vehicle-id").value = sug.vehicle_id ? String(sug.vehicle_id) : "";
    if ($("#exp-add-vehicle-type") && sug.vehicle_expense_type) $("#exp-add-vehicle-type").value = sug.vehicle_expense_type;
    if ($("#exp-add-odometer")) $("#exp-add-odometer").value = sug.odometer_km != null ? String(sug.odometer_km) : "";
    if ($("#exp-add-fuel-liters")) $("#exp-add-fuel-liters").value = sug.fuel_liters != null ? String(sug.fuel_liters) : "";
    if ($("#exp-add-valid-until")) $("#exp-add-valid-until").value = sug.valid_until || "";
    pendingReceiptItems = Array.isArray(sug.items) ? sug.items : [];
    if (sug.receipt_asset_uri) $("#exp-add-receipt-badge")?.classList.remove("hidden");
    payerSplitControllers.expAdd?.syncExternal?.();
  }

  function clearPendingReceiptAttachment() {
    if ($("#exp-add-receipt-uri")) $("#exp-add-receipt-uri").value = "";
    pendingReceiptItems = [];
    $("#exp-add-receipt-badge")?.classList.add("hidden");
    const st = $("#exp-receipt-upload-status");
    if (st) st.innerHTML = "";
  }

  async function handleReceiptFileUpload(file) {
    if (!file) return;
    const statusBox = $("#exp-receipt-upload-status");
    const payer = $("#exp-receipt-payer")?.value || window.AlfredAuth?.getCurrentUserId?.() || window.AlfredHousehold?.primaryAdultId?.() || "przemek";
    const ben = $("#exp-receipt-ben")?.value || "";
    const scope = $("#exp-receipt-scope")?.value || "HOUSEHOLD";
    const autoSave = !!$("#exp-receipt-autosave")?.checked;
    const autoCat = $("#exp-receipt-autocat") ? !!$("#exp-receipt-autocat").checked : true;
    const targetSec = $("#exp-receipt-target-section")?.value || "auto";
    const ocrEngine = $("#exp-receipt-ocr-engine")?.value || "auto";
    const engineLabel = ocrEngine.startsWith("gemini") ? "Gemini Vision" : ocrEngine === "local_only" ? "lokalny Gemma-4-12B" : "OCR + AI";

    if (statusBox) {
      statusBox.innerHTML = `<div class="alert alert-info">🔍 Przesyłanie dokumentu <strong>${esc(file.name || "dokument")}</strong>, odczyt (${esc(engineLabel)}) i automatyczna kategoryzacja…</div>`;
    }
    try {
      const dataUrl = await readFileAsDataUrl(file);
      const res = await apiJson("/api/expenses/receipt/parse", {
        method: "POST",
        body: JSON.stringify({
          image_b64: dataUrl,
          filename: file.name || "dokument.jpg",
          mime: file.type || (String(file.name || "").toLowerCase().endsWith(".pdf") ? "application/pdf" : "image/jpeg"),
          paid_by: payer,
          beneficiary: ben,
          scope,
          ocr_engine: ocrEngine,
          auto_categorize: autoCat,
          target_section: targetSec !== "auto" ? targetSec : "",
          auto_save: autoSave,
          run_ocr: true,
        }),
      });
      const sug = res.suggested || {};
      const clf = res.classification || {};
      lastScanSuggested = sug;
      const assetUri = sug.receipt_asset_uri || "";
      const imgUrl = `/api/assets/local?uri=${encodeURIComponent(assetUri)}`;
      const isPdf = /\.pdf(\?.*)?$/i.test(assetUri) || String(res.asset?.mime || "") === "application/pdf";
      const thumbHtml = isPdf
        ? `<a href="${imgUrl}" target="_blank" rel="noopener" class="btn btn-secondary btn-sm" style="align-self:flex-start;white-space:nowrap">📄 Otwórz PDF</a>`
        : `<a href="${imgUrl}" target="_blank" rel="noopener"><img loading="lazy" decoding="async" src="${imgUrl}&thumb=1" alt="Dokument" style="max-width:86px;max-height:115px;border-radius:6px;border:1px solid var(--border)" /></a>`;

      const backendBadge = res.ocr_ok
        ? (res.ocr_backend === "gemini"
            ? `<span class="pill pill-purple">✨ Gemini (${esc(res.ocr_model || "vision")})</span>`
            : `<span class="pill pill-ok">🏠 Gemma lokalnie (${esc(res.ocr_model || "gemma-4-12b")})</span>`) +
          (res.ocr_fallback_used ? ` <span class="pill pill-muted" title="${esc(res.ocr_fallback_reason || "")}">↪️ fallback</span>` : "")
        : "";
      const secLbl = SECTION_LABELS[sug.expense_section] || sug.expense_section_label || "🛒 Zakupy i wydatki";
      const docLbl = DOC_TYPE_LABELS[sug.document_type] || sug.document_type_label || "🧾 Paragon";

      if (res.saved && res.expense) {
        clearPendingReceiptAttachment();
        const destSub = res.expense.expense_section === "vehicles" ? "vehicles" : res.expense.expense_section === "bills" ? "recurring" : "single";
        showToast(`✅ Zapisano w ${secLbl}: ${res.expense.title} (${fmtPln(res.expense.amount, res.expense.currency)})`);
        if (statusBox) {
          const savedItemsHtml = renderReceiptItemsTableHtml(res.expense.items || sug.items || [], res.expense.currency || sug.currency || "PLN");
          statusBox.innerHTML = `<div class="alert alert-ok" style="display:flex;gap:12px;align-items:flex-start;flex-wrap:wrap">
            ${thumbHtml}
            <div style="flex:1;min-width:240px">
              <strong>✅ Auto-zapisano #${res.expense.expense_id}: ${esc(res.expense.title)} — ${fmtPln(res.expense.amount, res.expense.currency)}</strong>
              <span class="pill pill-blue">${esc(secLbl)}</span> <span class="pill pill-muted">${esc(docLbl)}</span> ${backendBadge}
              <div class="muted-note mt-4">Płatnik: ${esc(payerLbl(res.expense.paid_by))} • Dotyczy: ${esc(benLbl(res.expense.beneficiary, res.expense.beneficiary_label))} • <button type="button" class="btn btn-ghost btn-xs" onclick="switchTab('expenses','${destSub}')">Zobacz w ${esc(secLbl)} →</button></div>
              ${savedItemsHtml}
            </div>
          </div>`;
        }
        await loadExpensesTab();
        return;
      }

      // Pre-fill form & switch mode automatically according to AI classification
      applyScanSuggestionToForm(sug);

      const sumBadge = sug.needs_review
        ? `<span class="pill pill-warn">⚠️ Różnica sumy pozycji (${fmtPln(sug.items_sum, sug.currency)}) — sprawdź kwotę</span>`
        : sug.items_sum != null
        ? `<span class="pill pill-ok">✅ Suma ${pendingReceiptItems.length} pozycji zgodna (${fmtPln(sug.items_sum, sug.currency)})</span>`
        : "";
      const itemsPreview = pendingReceiptItems.length
        ? renderReceiptItemsTableHtml(pendingReceiptItems, sug.currency || "PLN")
        : "";
      const clfDetails = [];
      if (sug.vehicle_name) clfDetails.push(`Pojazd: ${sug.vehicle_name}`);
      if (sug.vehicle_expense_type_label) clfDetails.push(sug.vehicle_expense_type_label);
      if (sug.fuel_liters) clfDetails.push(`${sug.fuel_liters} L`);
      if (sug.odometer_km) clfDetails.push(`${sug.odometer_km} km`);
      if (sug.document_number) clfDetails.push(`Nr: ${sug.document_number}`);
      if (sug.valid_until) clfDetails.push(`Ważne do: ${fmtDateOnly(sug.valid_until)}`);
      if (clf.reason) clfDetails.push(clf.reason);

      const clfBanner = `<div class="scan-clf-banner">
        <span>🤖 <strong>Auto-kategoryzacja:</strong></span>
        <span class="pill pill-blue">${esc(secLbl)}</span>
        <span class="pill pill-purple">${esc(docLbl)}</span>
        <span class="pill pill-muted">${esc(sug.category || "inne")}</span>
        ${clfDetails.length ? `<span class="muted-note">${esc(clfDetails.join(" • "))}</span>` : ""}
        <span class="btn-row" style="gap:4px;margin-left:auto">
          <span class="muted-note" style="font-size:11px">Zmień na:</span>
          <button type="button" class="btn btn-secondary btn-xs" data-scan-route="purchases">🛒 Zakupy</button>
          <button type="button" class="btn btn-secondary btn-xs" data-scan-route="bill_onetime">🧾 Opłata 1×</button>
          <button type="button" class="btn btn-secondary btn-xs" data-scan-route="bill_recurring">🔁 Opłata cykla</button>
          <button type="button" class="btn btn-secondary btn-xs" data-scan-route="vehicles">🚗 Pojazdy</button>
        </span>
      </div>`;

      const ocrWarn = !res.ocr_ok
        ? `<div class="muted-note mt-4" style="color:var(--warn)">⚠️ Odczyt OCR niedostępny (${esc(res.ocr_error || "brak danych")}) — dokument został zapisany lokalnie, wpisz kwotę ręcznie poniżej i zapisz.</div>`
        : `<div class="muted-note mt-4">Formularz poniżej został automatycznie przełączony i wypełniony — sprawdź dane i kliknij przycisk zapisu.</div>`;

      if (statusBox) {
        statusBox.innerHTML = `<div class="alert alert-info" style="display:flex;gap:12px;align-items:flex-start;flex-wrap:wrap">
          ${thumbHtml}
          <div style="flex:1;min-width:240px">
            <div><strong>${esc(docLbl)}: ${esc(sug.merchant || sug.title || "Dokument")}</strong> ${sug.amount != null ? `— <strong>${fmtPln(sug.amount, sug.currency)}</strong>` : ""} ${backendBadge} ${sumBadge}</div>
            ${clfBanner}
            ${ocrWarn}
            ${itemsPreview}
          </div>
        </div>`;
      }
      $("#exp-add-amount")?.focus();
      showToast(res.ocr_ok ? `🤖 Rozpoznano: ${secLbl} (${docLbl})` : "📎 Dokument wgrany — uzupełnij kwotę poniżej");
    } catch (err) {
      if (statusBox) statusBox.innerHTML = `<div class="alert alert-err">❌ Błąd przesyłania dokumentu: ${esc(err.message)}</div>`;
      showToast(err.message, true);
    }
  }

  const RECEIPT_UNIT_OPTIONS = ["szt.", "kg", "g", "dag", "l", "ml", "opak.", "m"];

  function formatReceiptQty(it) {
    if (!it || typeof it !== "object") return "1 szt.";
    if (it.quantity_display) return String(it.quantity_display);
    const qRaw = it.quantity != null ? Number(it.quantity) : 1;
    const q = Number.isFinite(qRaw) && qRaw > 0 ? qRaw : 1;
    const isInt = Math.abs(q - Math.round(q)) <= 1e-6;
    const qStr = isInt ? String(Math.round(q)) : q.toFixed(3).replace(/0+$/, "").replace(/\.$/, "").replace(".", ",");
    const unit = it.unit ? String(it.unit) : (isInt ? "szt." : "kg");
    return `${qStr} ${unit}`.trim();
  }

  function renderReceiptItemsTableHtml(items, currency = "PLN") {
    const arr = Array.isArray(items) ? items : [];
    if (!arr.length) return "";
    let totalSum = 0;
    let hasSum = false;
    const rows = arr
      .map((it) => {
        if (typeof it !== "object" || !it) {
          return `<tr><td colspan="5">${esc(String(it))}</td></tr>`;
        }
        const nm = it.name || it.raw_name || "?";
        const catIcon = it.category_icon || "📦";
        const catLbl = it.category_label || "Inne";
        const catColor = it.category_color || "#94a3b8";
        const catBadge = `<span class="receipt-cat-chip" style="border-color:${esc(catColor)}55;font-size:10.5px;padding:1px 6px">${catIcon} ${esc(catLbl)}</span>`;
        const qtyDisp = formatReceiptQty(it);
        const qNum = Number(it.quantity ?? 1);
        const isWeightOrMulti = (Number.isFinite(qNum) && Math.abs(qNum - 1) > 1e-6) || (it.unit && it.unit !== "szt.");
        const up = it.unit_price != null ? fmtPln(it.unit_price, currency) : "—";
        const disc = Number(it.discount || 0);
        const discHtml = disc > 0.004 ? `<span style="color:#34d399">−${fmtPln(disc, currency)}</span>` : '<span class="muted-note">—</span>';
        const pr = it.amount != null ? it.amount : it.price;
        if (pr != null && Number.isFinite(Number(pr))) {
          totalSum += Number(pr);
          hasSum = true;
        }
        return `<tr>
          <td>${esc(nm)}</td>
          <td style="white-space:nowrap">${catBadge}</td>
          <td style="white-space:nowrap">${isWeightOrMulti ? `<span class="pill pill-blue" style="font-size:11px;padding:1px 6px">${esc(qtyDisp)}</span>` : `<span class="muted-note">${esc(qtyDisp)}</span>`}</td>
          <td style="white-space:nowrap;text-align:right" class="muted-note">${esc(up)}</td>
          <td style="white-space:nowrap;text-align:right">${discHtml}</td>
          <td style="white-space:nowrap;text-align:right"><strong>${pr != null ? fmtPln(pr, currency) : "—"}</strong></td>
        </tr>`;
      })
      .join("");
    const foot = hasSum
      ? `<tfoot><tr><td colspan="5" style="text-align:right" class="muted-note">Suma pozycji (${arr.length}):</td><td style="text-align:right"><strong>${fmtPln(totalSum, currency)}</strong></td></tr></tfoot>`
      : "";
    return `<div class="table-wrap mt-8" style="max-height:300px;overflow-y:auto">
      <table class="data-table" style="font-size:12px">
        <thead><tr><th>Produkt</th><th>Kategoria</th><th>Ilość / Waga</th><th style="text-align:right">Cena jedn.</th><th style="text-align:right">Rabat</th><th style="text-align:right">Kwota</th></tr></thead>
        <tbody>${rows}</tbody>
        ${foot}
      </table>
    </div>`;
  }

  function renderEditExpenseItemsRows(items) {
    const wrap = $("#exp-edit-items-wrap");
    const cntEl = $("#exp-edit-items-cnt");
    if (!wrap) return;
    const arr = Array.isArray(items) ? items : [];
    if (cntEl) cntEl.textContent = `${arr.length} poz.`;
    if (!arr.length) {
      wrap.innerHTML = `<div class="muted-note" style="font-size:12px;padding:4px">Brak pozycji paragonu — kliknij „➕ Dodaj pozycję”, aby dodać produkty ręcznie.</div>`;
      return;
    }
    const unitOpts = (cur) => {
      const u = cur || "szt.";
      const list = RECEIPT_UNIT_OPTIONS.includes(u) ? RECEIPT_UNIT_OPTIONS : [u, ...RECEIPT_UNIT_OPTIONS];
      return list.map((x) => `<option value="${esc(x)}"${x === u ? " selected" : ""}>${esc(x)}</option>`).join("");
    };
    wrap.innerHTML = arr
      .map((it) => {
        const obj = typeof it === "object" && it ? it : { name: String(it || "") };
        const nm = obj.name || obj.raw_name || "";
        const qVal = obj.quantity != null ? obj.quantity : 1;
        const unit = obj.unit || (Math.abs(Number(qVal) - Math.round(Number(qVal))) > 1e-6 ? "kg" : "szt.");
        const up = obj.unit_price != null ? obj.unit_price : "";
        const disc = obj.discount ? obj.discount : "";
        const amt = obj.amount != null ? obj.amount : (obj.price != null ? obj.price : "");
        const itemCat = obj.item_category || "";
        return `<div class="exp-edit-item-row">
          <input type="text" class="exp-it-name" placeholder="Produkt" value="${esc(nm)}" />
          <select class="exp-it-cat" title="Kategoria produktu (Auto = wykrywanie automatyczne)">${purchaseCatOptionsHtml(itemCat, true)}</select>
          <input type="text" class="exp-it-qty" placeholder="Ilość" value="${esc(qVal)}" title="Liczba sztuk lub waga (np. 2, 12, 0.664)" />
          <select class="exp-it-unit">${unitOpts(unit)}</select>
          <input type="text" class="exp-it-up" placeholder="Cena j." value="${esc(up)}" title="Cena jednostkowa" />
          <input type="text" class="exp-it-disc" placeholder="Rabat" value="${esc(disc)}" title="Rabat (zł)" />
          <input type="text" class="exp-it-amt" placeholder="Kwota" value="${esc(amt)}" title="Kwota końcowa po rabacie" />
          <button type="button" class="btn btn-danger btn-xs exp-it-del" aria-label="Usuń pozycję" title="Usuń pozycję">✕</button>
        </div>`;
      })
      .join("");
  }

  function collectEditExpenseItems() {
    const wrap = $("#exp-edit-items-wrap");
    if (!wrap) return [];
    const rows = Array.from(wrap.querySelectorAll(".exp-edit-item-row"));
    const out = [];
    for (const r of rows) {
      const nm = (r.querySelector(".exp-it-name")?.value || "").trim();
      const itemCat = (r.querySelector(".exp-it-cat")?.value || "").trim();
      const qStr = (r.querySelector(".exp-it-qty")?.value || "").trim().replace(",", ".");
      const unit = (r.querySelector(".exp-it-unit")?.value || "szt.").trim();
      const upStr = (r.querySelector(".exp-it-up")?.value || "").trim().replace(",", ".");
      const dStr = (r.querySelector(".exp-it-disc")?.value || "").trim().replace(",", ".");
      const aStr = (r.querySelector(".exp-it-amt")?.value || "").trim().replace(",", ".");
      if (!nm && !aStr) continue;
      const qNum = Number(qStr);
      const upNum = upStr !== "" ? Number(upStr) : null;
      const dNum = dStr !== "" ? Number(dStr) : 0;
      const aNum = aStr !== "" ? Number(aStr) : null;
      out.push({
        name: nm || "Pozycja",
        raw_name: nm || "Pozycja",
        item_category: itemCat || null,
        quantity: Number.isFinite(qNum) && qNum > 0 ? qNum : 1,
        unit,
        unit_price: upNum !== null && Number.isFinite(upNum) ? upNum : null,
        discount: Number.isFinite(dNum) ? Math.abs(dNum) : 0,
        amount: aNum !== null && Number.isFinite(aNum) ? aNum : null,
        price: aNum !== null && Number.isFinite(aNum) ? aNum : null,
      });
    }
    return out;
  }

  function syncEditExpenseVehicleFieldsVisibility() {
    const sec = $("#exp-edit-section")?.value || "purchases";
    const hasVeh = Boolean($("#exp-edit-vehicle-id")?.value);
    $("#exp-edit-vehicle-fields")?.classList.toggle("hidden", sec !== "vehicles" && !hasVeh);
  }

  function openExpenseEditModal(expenseId) {
    const ex = findExpenseById(expenseId);
    if (!ex) return;
    $("#exp-edit-id").value = String(ex.expense_id);
    $("#exp-edit-title").value = ex.title || "";
    if ($("#exp-edit-section")) $("#exp-edit-section").value = ex.expense_section || "purchases";
    if ($("#exp-edit-doc-type")) $("#exp-edit-doc-type").value = ex.document_type || "manual";
    if ($("#exp-edit-doc-number")) $("#exp-edit-doc-number").value = ex.document_number || "";
    $("#exp-edit-amount").value = String(ex.amount ?? "");
    $("#exp-edit-currency").value = ex.currency || "PLN";
    $("#exp-edit-cat").value = ex.category || "inne";
    $("#exp-edit-merchant").value = ex.merchant || "";
    $("#exp-edit-payer").value = ex.paid_by || "przemek";
    $("#exp-edit-ben").value = ex.beneficiary || "wspolne";
    $("#exp-edit-date").value = ex.expense_date || todayIso();
    $("#exp-edit-scope").value = ex.scope || "HOUSEHOLD";
    $("#exp-edit-notes").value = ex.notes || "";
    $("#exp-edit-receipt-uri").value = ex.receipt_asset_uri || "";
    if ($("#exp-edit-vehicle-id")) $("#exp-edit-vehicle-id").value = ex.vehicle_id ? String(ex.vehicle_id) : "";
    if ($("#exp-edit-vehicle-type")) $("#exp-edit-vehicle-type").value = ex.vehicle_expense_type || "";
    if ($("#exp-edit-odometer")) $("#exp-edit-odometer").value = ex.odometer_km != null ? String(ex.odometer_km) : "";
    if ($("#exp-edit-fuel-liters")) $("#exp-edit-fuel-liters").value = ex.fuel_liters != null ? String(ex.fuel_liters) : "";
    if ($("#exp-edit-valid-until")) $("#exp-edit-valid-until").value = ex.valid_until || "";
    syncEditExpenseVehicleFieldsVisibility();
    updateEditReceiptInfo(ex.receipt_asset_uri || "");
    renderEditExpenseItemsRows(ex.items || []);
    initAllPayerSplitControllers();
    payerSplitControllers.expEdit?.loadFromItem(ex);
    $("#exp-edit-modal-title").textContent = `✏️ Edycja wydatku #${ex.expense_id}`;
    $("#expense-edit-modal")?.classList.remove("hidden");
  }

  function updateEditReceiptInfo(uri) {
    const info = $("#exp-edit-receipt-info");
    const remBtn = $("#btn-exp-edit-receipt-remove");
    if (uri) {
      const url = `/api/assets/local?uri=${encodeURIComponent(uri)}`;
      const isPdf = /\.pdf(\?.*)?$/i.test(String(uri));
      if (info) info.innerHTML = `<a href="${url}" target="_blank" rel="noopener">${isPdf ? "📄 Zobacz PDF" : "🧾 Zobacz dokument"}</a> (<code>${esc(uri)}</code>)`;
      remBtn?.classList.remove("hidden");
    } else {
      if (info) info.textContent = "Brak załączonego dokumentu";
      remBtn?.classList.add("hidden");
    }
  }

  function syncRecVariableInputs(prefix) {
    const isVar = !!$(`#${prefix}-variable`)?.checked;
    const isOnce = ($(`#${prefix}-cadence`)?.value || "") === "once";
    const amtEl = $(`#${prefix}-amount`);
    const autoEl = $(`#${prefix}-autolog`);
    const intEl = $(`#${prefix}-interval`);
    const domEl = $(`#${prefix}-dom`);
    if (amtEl) {
      amtEl.disabled = isVar;
      if (isVar) amtEl.value = "";
      amtEl.placeholder = isVar ? "Kwota zmienna" : "Kwota (puste = zmienna)";
    }
    if (autoEl && (isVar || isOnce)) {
      autoEl.checked = false;
      autoEl.disabled = true;
    } else if (autoEl) {
      autoEl.disabled = false;
    }
    if (intEl) intEl.disabled = isOnce;
    if (domEl) domEl.disabled = isOnce;
    if (prefix === "rec-add") payerSplitControllers.recAdd?.syncExternal?.();
    if (prefix === "rec-edit") payerSplitControllers.recEdit?.syncExternal?.();
  }

  let recEditRateCtx = { origAmount: null, nextDue: "", loggedCount: 0, currency: "PLN", historyDraft: [], historyDirty: false };
  let recLogRateCtx = { rule: null, amountTouched: false };

  function _parseRateNum(v) {
    const s = String(v ?? "").trim().replace(/\s+/g, "").replace(",", ".");
    if (!s) return null;
    const n = Number(s);
    return Number.isFinite(n) && n > 0 ? Math.round(n * 100) / 100 : null;
  }

  function _resolveRecAmountForDate(rec, isoDate) {
    if (!rec || rec.is_variable_amount || (rec.amount == null && rec.base_amount == null)) return null;
    const hist = Array.isArray(rec.amount_history) ? rec.amount_history : [];
    const target = String(isoDate || todayIso()).slice(0, 10);
    if (hist.length) {
      let chosen = null;
      for (const h of hist) {
        if (String(h.effective_from || "") <= target) chosen = h;
        else break;
      }
      if (chosen && chosen.amount != null) return Number(chosen.amount);
      if (hist[0]?.amount != null) return Number(hist[0].amount);
    }
    return rec.amount != null ? Number(rec.amount) : (rec.base_amount != null ? Number(rec.base_amount) : null);
  }

  function renderRecEditHistoryRows() {
    const listEl = $("#rec-edit-history-rows");
    const cntEl = $("#rec-edit-history-count");
    const rows = recEditRateCtx.historyDraft || [];
    if (cntEl) cntEl.textContent = String(rows.length);
    if (!listEl) return;
    if (!rows.length) {
      listEl.innerHTML = `<div class="muted-note" style="font-size:11.5px">Brak zapisanych zmian stawek — pierwsza zmiana kwoty automatycznie utworzy historię (z zachowaniem poprzedniej stawki).</div>`;
      return;
    }
    listEl.innerHTML = rows
      .map(
        (h, idx) => `<div class="rec-rate-hist-row" data-hist-idx="${idx}">
          <input type="date" class="rec-hist-date" value="${esc(h.effective_from || "")}" title="Obowiązuje od daty" />
          <input type="text" class="rec-hist-amt" value="${esc(h.amount != null ? String(h.amount) : "")}" placeholder="np. 524,00" title="Kwota (${esc(recEditRateCtx.currency)})" />
          <input type="text" class="rec-hist-note" value="${esc(h.note || "")}" placeholder="Opis (opcjonalnie)" maxlength="140" />
          <button type="button" class="btn btn-ghost btn-xs rec-hist-del" data-hist-del="${idx}" title="Usuń wpis z harmonogramu">✕</button>
        </div>`
      )
      .join("");
  }

  function collectRecEditHistoryDraft() {
    const listEl = $("#rec-edit-history-rows");
    if (!listEl) return recEditRateCtx.historyDraft || [];
    const out = [];
    listEl.querySelectorAll(".rec-rate-hist-row").forEach((row) => {
      const d = (row.querySelector(".rec-hist-date")?.value || "").trim();
      const amt = _parseRateNum(row.querySelector(".rec-hist-amt")?.value);
      const note = (row.querySelector(".rec-hist-note")?.value || "").trim();
      if (d && amt != null) {
        out.push({ effective_from: d, amount: amt, note });
      }
    });
    return out;
  }

  function syncRecEditAmountChangeUI() {
    const isVar = !!$("#rec-edit-variable")?.checked;
    const cad = $("#rec-edit-cadence")?.value || "monthly";
    const isOnce = cad === "once";
    const typedAmt = _parseRateNum($("#rec-edit-amount")?.value);
    const immNote = $("#rec-edit-immutable-note");
    const chgBox = $("#rec-edit-amount-change-box");
    const histDet = $("#rec-edit-history-details");

    if (immNote) {
      if (!isVar && !isOnce && recEditRateCtx.loggedCount > 0) {
        immNote.innerHTML = `🛡️ Zmiana kwoty opłaty stałej dotyczy <strong>wyłącznie przyszłych płatności</strong> — już zaksięgowane instancje (<strong>${recEditRateCtx.loggedCount}</strong> szt.) pozostaną bez zmian.`;
        immNote.classList.remove("hidden");
      } else {
        immNote.classList.add("hidden");
      }
    }
    if (histDet) {
      histDet.classList.toggle("hidden", isVar || isOnce);
    }
    const amtChanged =
      !isVar &&
      !isOnce &&
      typedAmt != null &&
      recEditRateCtx.origAmount != null &&
      Math.abs(typedAmt - recEditRateCtx.origAmount) >= 0.005;
    if (chgBox) {
      chgBox.classList.toggle("hidden", !amtChanged);
    }
    const nextBtn = $("#btn-rec-edit-eff-next");
    if (nextBtn) {
      const nd = ($("#rec-edit-next-due")?.value || recEditRateCtx.nextDue || "").trim();
      nextBtn.textContent = nd ? `Od nast. terminu (${fmtDateOnly(nd)})` : "Od nast. terminu";
      nextBtn.classList.toggle("hidden", !nd);
    }
  }

  function syncRecLogUpdateRuleBox() {
    const wrap = $("#rec-log-update-rule-wrap");
    const chk = $("#rec-log-update-rule");
    const lbl = $("#rec-log-update-rule-lbl");
    const r = recLogRateCtx.rule;
    if (!wrap || !chk || !r || r.is_variable_amount || r.cadence === "once" || r.is_one_time) {
      if (wrap) wrap.classList.add("hidden");
      if (chk) chk.checked = false;
      return;
    }
    const dVal = ($("#rec-log-date")?.value || todayIso()).trim();
    const expected = _resolveRecAmountForDate(r, dVal);
    const typed = _parseRateNum($("#rec-log-amount")?.value);
    const differs = typed != null && expected != null && Math.abs(typed - expected) >= 0.005;
    wrap.classList.toggle("hidden", !differs);
    if (!differs) {
      chk.checked = false;
    } else if (lbl) {
      lbl.innerHTML = `Zaktualizuj też stałą kwotę reguły na <strong>${fmtPln(typed, r.currency)}</strong> od <strong>${esc(fmtDateOnly(dVal))}</strong> <span class="muted-note">(nie zmieni już zaksięgowanych wpisów)</span>`;
    }
  }

  function bindRecRateHistoryEventsOnce() {
    const editModal = $("#recurring-edit-modal");
    if (editModal && !editModal.dataset.rateHistBound) {
      editModal.dataset.rateHistBound = "1";
      $("#rec-edit-amount")?.addEventListener("input", syncRecEditAmountChangeUI);
      $("#rec-edit-variable")?.addEventListener("change", syncRecEditAmountChangeUI);
      $("#rec-edit-cadence")?.addEventListener("change", syncRecEditAmountChangeUI);
      $("#rec-edit-next-due")?.addEventListener("change", syncRecEditAmountChangeUI);
      $("#btn-rec-edit-eff-next")?.addEventListener("click", () => {
        const nd = ($("#rec-edit-next-due")?.value || recEditRateCtx.nextDue || "").trim();
        if (nd && $("#rec-edit-amount-eff-from")) $("#rec-edit-amount-eff-from").value = nd;
      });
      $("#btn-rec-edit-history-add")?.addEventListener("click", () => {
        recEditRateCtx.historyDraft = collectRecEditHistoryDraft();
        recEditRateCtx.historyDraft.push({
          effective_from: ($("#rec-edit-next-due")?.value || todayIso()).trim(),
          amount: _parseRateNum($("#rec-edit-amount")?.value) ?? recEditRateCtx.origAmount ?? "",
          note: "",
        });
        recEditRateCtx.historyDirty = true;
        renderRecEditHistoryRows();
      });
      $("#rec-edit-history-rows")?.addEventListener("click", (ev) => {
        const delBtn = ev.target?.closest?.("[data-hist-del]");
        if (!delBtn) return;
        const idx = Number(delBtn.getAttribute("data-hist-del"));
        recEditRateCtx.historyDraft = collectRecEditHistoryDraft();
        if (Number.isInteger(idx) && idx >= 0 && idx < recEditRateCtx.historyDraft.length) {
          recEditRateCtx.historyDraft.splice(idx, 1);
          recEditRateCtx.historyDirty = true;
          renderRecEditHistoryRows();
        }
      });
      $("#rec-edit-history-rows")?.addEventListener("input", () => {
        recEditRateCtx.historyDirty = true;
      });
      $("#rec-edit-history-rows")?.addEventListener("change", () => {
        recEditRateCtx.historyDirty = true;
      });
    }
    const logModal = $("#recurring-log-modal");
    if (logModal && !logModal.dataset.rateLogBound) {
      logModal.dataset.rateLogBound = "1";
      $("#rec-log-amount")?.addEventListener("input", () => {
        recLogRateCtx.amountTouched = true;
        syncRecLogUpdateRuleBox();
      });
      $("#rec-log-date")?.addEventListener("change", () => {
        const r = recLogRateCtx.rule;
        if (r && !recLogRateCtx.amountTouched && !r.is_variable_amount) {
          const resolved = _resolveRecAmountForDate(r, $("#rec-log-date")?.value);
          if (resolved != null && $("#rec-log-amount")) {
            $("#rec-log-amount").value = String(resolved);
          }
        }
        syncRecLogUpdateRuleBox();
      });
    }
  }

  function openRecurringEditModal(recurringId) {
    const r = (expensesCache?.recurring || []).find((x) => x.recurring_id === Number(recurringId)) ||
      (vehiclesCache?.recurring || []).find((x) => x.recurring_id === Number(recurringId));
    if (!r) return;
    bindRecRateHistoryEventsOnce();
    $("#rec-edit-id").value = String(r.recurring_id);
    $("#rec-edit-title").value = r.title || "";
    $("#rec-edit-variable").checked = !!r.is_variable_amount;
    $("#rec-edit-amount").value = r.amount != null ? String(r.amount) : "";
    $("#rec-edit-currency").value = r.currency || "PLN";
    $("#rec-edit-cat").value = r.category || "dom i rachunki";
    $("#rec-edit-merchant").value = r.merchant || "";
    $("#rec-edit-payer").value = r.paid_by || "przemek";
    $("#rec-edit-ben").value = r.beneficiary || "dom";
    $("#rec-edit-cadence").value = r.cadence || "monthly";
    $("#rec-edit-interval").value = String(r.interval_count || 1);
    $("#rec-edit-dom").value = r.day_of_month != null ? String(r.day_of_month) : "";
    $("#rec-edit-start-date").value = r.start_date || todayIso();
    $("#rec-edit-next-due").value = r.next_due_date || todayIso();
    $("#rec-edit-end-date").value = r.end_date || "";
    if ($("#rec-edit-vehicle-id")) $("#rec-edit-vehicle-id").value = r.vehicle_id ? String(r.vehicle_id) : "";
    if ($("#rec-edit-vehicle-type")) $("#rec-edit-vehicle-type").value = r.vehicle_expense_type || "";
    $("#rec-edit-scope").value = r.scope || "HOUSEHOLD";
    $("#rec-edit-remind").value = String(r.remind_days_before ?? 3);
    $("#rec-edit-autolog").checked = !!r.auto_log;
    $("#rec-edit-active").checked = !!r.active;
    $("#rec-edit-notes").value = r.notes || "";
    recEditRateCtx = {
      origAmount: r.amount != null ? Number(r.amount) : null,
      nextDue: r.next_due_date || "",
      loggedCount: Number(r.logged_count || 0),
      currency: r.currency || "PLN",
      historyDraft: Array.isArray(r.amount_history) ? r.amount_history.map((h) => ({ ...h })) : [],
      historyDirty: false,
    };
    if ($("#rec-edit-amount-eff-from")) $("#rec-edit-amount-eff-from").value = todayIso();
    if ($("#rec-edit-amount-note")) $("#rec-edit-amount-note").value = "";
    const histDet = $("#rec-edit-history-details");
    if (histDet) histDet.open = recEditRateCtx.historyDraft.length > 1 || !!r.next_rate_change;
    renderRecEditHistoryRows();
    syncRecVariableInputs("rec-edit");
    syncRecEditAmountChangeUI();
    initAllPayerSplitControllers();
    payerSplitControllers.recEdit?.loadFromItem(r);
    $("#rec-edit-modal-title").textContent = `✏️ Edycja opłaty #${r.recurring_id}`;
    $("#recurring-edit-modal")?.classList.remove("hidden");
  }

  function openRecurringLogModal(recurringId) {
    const r = (expensesCache?.recurring || []).find((x) => x.recurring_id === Number(recurringId)) ||
      (vehiclesCache?.recurring || []).find((x) => x.recurring_id === Number(recurringId)) ||
      (expensesCache?.analytics?.upcoming_14d || []).find((x) => x.recurring_id === Number(recurringId));
    if (!r) return;
    bindRecRateHistoryEventsOnce();
    recLogRateCtx = { rule: r, amountTouched: false };
    $("#rec-log-id").value = String(r.recurring_id);
    const dueIso = r.next_due_date || todayIso();
    $("#rec-log-title-sub").textContent = `${r.title} • termin: ${fmtDateOnly(dueIso)}`;
    const resolvedAmt = _resolveRecAmountForDate(r, dueIso);
    const defAmt = resolvedAmt != null ? resolvedAmt : (r.next_due_amount != null ? r.next_due_amount : (r.amount != null ? r.amount : (r.last_actual_amount != null ? r.last_actual_amount : "")));
    $("#rec-log-amount").value = defAmt !== "" ? String(defAmt) : "";
    $("#rec-log-date").value = dueIso;
    $("#rec-log-payer").value = r.paid_by || "przemek";
    $("#rec-log-ben").value = r.beneficiary || "dom";
    $("#rec-log-notes").value = r.notes || "";
    if ($("#rec-log-update-rule")) $("#rec-log-update-rule").checked = false;
    const hint = $("#rec-log-hint");
    if (hint) {
      if (r.cadence === "once" || r.is_one_time) {
        hint.innerHTML = `1️⃣ <strong>Jednorazowa opłata.</strong> Po zaksięgowaniu zostanie oznaczona jako zrealizowana i trafi do historii Opłat.`;
      } else if (r.is_variable_amount) {
        hint.innerHTML = r.last_actual_amount != null
          ? `〰️ <strong>Rachunek o zmiennej kwocie.</strong> Podpowiedź z poprzedniego okresu: <strong>${fmtPln(r.last_actual_amount, r.currency)}</strong>${r.avg_actual_amount != null ? ` (średnia: ${fmtPln(r.avg_actual_amount, r.currency)})` : ""}. Wpisz rzeczywistą kwotę z faktury.`
          : `〰️ <strong>Rachunek o zmiennej kwocie.</strong> Wpisz rzeczywistą kwotę z bieżącej faktury — po zapisie termin przesunie się na kolejny okres.`;
      } else {
        hint.innerHTML = `Stała stawka na ${esc(fmtDateOnly(dueIso))}: <strong>${fmtPln(defAmt || r.amount, r.currency)}</strong> (możesz ją skorygować dla tej jednej płatności lub opcjonalnie zaktualizować na przyszłość — bez wpływu na wcześniejsze wpisy).`;
      }
    }
    syncRecLogUpdateRuleBox();
    initAllPayerSplitControllers();
    payerSplitControllers.recLog?.loadFromItem(r);
    $("#recurring-log-modal")?.classList.remove("hidden");
    setTimeout(() => $("#rec-log-amount")?.focus(), 40);
  }

  function exportExpensesCsv(which = "overview") {
    const qs = new URLSearchParams();
    if (which === "single") {
      const sec = $("#exp-filter-section")?.value || "purchases";
      const sScope = $("#exp-single-filter-scope")?.value || "";
      const cat = $("#exp-filter-cat")?.value || "all";
      const docType = $("#exp-filter-doc-type")?.value || "all";
      const payer = $("#exp-filter-payer")?.value || "all";
      const ben = $("#exp-filter-ben")?.value || "all";
      const src = $("#exp-filter-source")?.value || "all";
      if (sec) qs.set("section", sec);
      if (sScope) qs.set("scope", sScope);
      if (cat && cat !== "all") qs.set("category", cat);
      if (docType && docType !== "all") qs.set("document_type", docType);
      if (payer && payer !== "all") qs.set("paid_by", payer);
      if (ben && ben !== "all") qs.set("beneficiary", ben);
      if (src && src !== "all") qs.set("source", src);
    } else if (which === "bills") {
      qs.set("section", "bills");
    } else if (which === "vehicles") {
      qs.set("section", "vehicles");
      const vid = $("#veh-filter-vehicle")?.value || "all";
      const vtype = $("#veh-filter-type")?.value || "all";
      const payer = $("#veh-filter-payer")?.value || "all";
      const vScope = $("#veh-filter-scope")?.value || "";
      if (vid && vid !== "all") qs.set("vehicle_id", vid);
      if (vtype && vtype !== "all") qs.set("vehicle_expense_type", vtype);
      if (payer && payer !== "all") qs.set("paid_by", payer);
      if (vScope) qs.set("scope", vScope);
    } else {
      const mode = $("#exp-ov-period-mode")?.value || "month";
      if (mode === "month") qs.set("month", $("#exp-month-picker")?.value || currentMonthIso());
      else if (mode === "year") qs.set("year", $("#exp-year-picker")?.value || String(new Date().getFullYear()));
      else if (mode === "range") {
        if ($("#exp-ov-date-from")?.value) qs.set("date_from", $("#exp-ov-date-from").value);
        if ($("#exp-ov-date-to")?.value) qs.set("date_to", $("#exp-ov-date-to").value);
      }
      const ovScope = $("#exp-filter-scope")?.value || "";
      if (ovScope) qs.set("scope", ovScope);
    }
    window.location.href = `/api/expenses/export.csv?${qs.toString()}`;
  }

  function showReceiptPreview(expenseId, boxSelector = "#exp-receipt-preview") {
    const box = $(boxSelector) || $("#exp-receipt-preview");
    if (!box) return;
    const ex = findExpenseById(expenseId);
    if (!ex) return;
    const hasAsset = !!ex.receipt_asset_uri;
    const assetUrl = hasAsset ? `/api/assets/local?uri=${encodeURIComponent(ex.receipt_asset_uri)}` : "";
    const isImageAsset = hasAsset && /\.(jpe?g|png|webp|gif|bmp|avif|heic)(\?.*)?$/i.test(String(ex.receipt_asset_uri));
    const isPdfAsset = hasAsset && /\.pdf(\?.*)?$/i.test(String(ex.receipt_asset_uri));
    const imgHtml = isImageAsset
      ? `<a href="${assetUrl}" target="_blank" rel="noopener"><img loading="lazy" decoding="async" src="${assetUrl}&thumb=1" alt="Dokument" style="max-width:160px;max-height:220px;border-radius:8px;border:1px solid var(--border)" /></a>`
      : (hasAsset
        ? `<a href="${assetUrl}" target="_blank" rel="noopener" class="btn btn-secondary btn-sm" style="align-self:flex-start;white-space:nowrap" title="Otwórz zarchiwizowany dokument">${isPdfAsset ? "📄 Otwórz dokument PDF" : "📄 Oryginał dokumentu"}</a>`
        : "");
    const itemsHtml = renderReceiptItemsTableHtml(ex.items || [], ex.currency || "PLN");
    const catBreak = Array.isArray(ex.items_category_breakdown) ? ex.items_category_breakdown : [];
    const catChipsHtml = catBreak.length
      ? `<div class="receipt-cat-chips">${catBreak
          .map(
            (c) => `<span class="receipt-cat-chip" style="border-color:${esc(c.color || "#475569")}66">${c.icon} <strong>${esc(c.label)}</strong>: ${fmtPln(c.amount_pln, ex.currency)} <span class="muted-note">(${c.pct}%)</span></span>`
          )
          .join("")}</div>`
      : "";
    const docTag = DOC_TYPE_LABELS[ex.document_type] || "🧾 Dokument";
    const metaExtra = [
      ex.document_number ? `Nr: ${ex.document_number}` : "",
      ex.vehicle_name ? `Pojazd: ${ex.vehicle_name}` : "",
      ex.fuel_liters != null ? `Paliwo: ${ex.fuel_liters} L` : "",
      ex.odometer_km != null ? `Przebieg: ${Number(ex.odometer_km).toLocaleString("pl-PL")} km` : "",
      ex.valid_until ? `Ważne do: ${fmtDateOnly(ex.valid_until)}` : "",
    ].filter(Boolean);
    box.innerHTML = `<div class="alert alert-info" style="display:flex;gap:14px;align-items:flex-start;flex-wrap:wrap">
      ${imgHtml}
      <div style="flex:1;min-width:260px">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
          <strong>${esc(docTag)} • ${esc(ex.title)} — ${fmtPln(ex.amount, ex.currency)} (${esc(fmtDateOnly(ex.expense_date))})</strong>
          <div class="btn-row" style="gap:6px">
            <button type="button" class="btn btn-secondary btn-sm" data-exp-edit="${ex.expense_id}">✏️ Edytuj</button>
            <button type="button" class="btn btn-secondary btn-sm" data-close-preview-box="${esc(boxSelector)}">✕ Zamknij</button>
          </div>
        </div>
        <div class="muted-note mt-4">Płatnik: <strong>${esc(payerDetailText(ex))}</strong> • Dotyczy: <strong>${esc(benLbl(ex.beneficiary, ex.beneficiary_label))}</strong>${metaExtra.length ? ` • ${esc(metaExtra.join(" • "))}` : ""}${hasAsset ? ` • Plik: <code>${esc(ex.receipt_asset_uri)}</code>` : ""}</div>
        ${catChipsHtml}
        ${itemsHtml || '<div class="muted-note mt-4">Brak rozpisanych pozycji towarowych na dokumencie.</div>'}
      </div>
    </div>`;
    box.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  // =========================================================================
  // 3. EVENT WIRING
  // =========================================================================

  document.addEventListener("DOMContentLoaded", () => {
    try {
      initAllPayerSplitControllers();
    } catch (err) {
      console.error("initAllPayerSplitControllers failed:", err);
    }
    // Shopping form submit
    $("#shop-add-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const rawName = ($("#shop-add-name")?.value || "").trim();
      if (!rawName) return;
      const isMulti = /[,;\n]/.test(rawName);
      try {
        const res = await apiJson("/api/shopping/add", {
          method: "POST",
          body: JSON.stringify({
            name: isMulti ? "" : rawName,
            items_text: isMulti ? rawName : "",
            quantity: ($("#shop-add-qty")?.value || "").trim(),
            store: ($("#shop-add-store")?.value || "").trim(),
            category: $("#shop-add-cat")?.value || "",
            priority: $("#shop-add-prio")?.value || "normal",
            scope: $("#shop-add-scope")?.value || "HOUSEHOLD",
            estimated_price: ($("#shop-add-price")?.value || "").trim() || null,
            note: ($("#shop-add-note")?.value || "").trim(),
          }),
        });
        $("#shop-add-name").value = "";
        if ($("#shop-add-qty")) $("#shop-add-qty").value = "";
        if ($("#shop-add-price")) $("#shop-add-price").value = "";
        if ($("#shop-add-note")) $("#shop-add-note").value = "";
        showToast(`🛒 Dodano do listy zakupów: ${res.count} poz.`);
        await loadShoppingTab();
      } catch (err) {
        showToast(err.message, true);
      }
    });

    const _wireExplicit = (cfg) =>
      window.AlfredListKit?.wireExplicitSearchBar ? window.AlfredListKit.wireExplicitSearchBar(cfg) : { clearDirty: () => {} };

    _wireExplicit({
      controls: ["#shop-filter-status", "#shop-filter-cat", "#shop-filter-store", "#shop-filter-scope"],
      button: "#btn-shop-filter-search",
      target: "#shopping-items-tbody",
      label: "⏳ Filtrowanie listy zakupów…",
      onSearch: () => loadShoppingTab(),
    });

    $("#btn-shop-sync-signal")?.addEventListener("click", async () => {
      try {
        const r = await apiJson("/api/shopping/sync-signal", { method: "POST", body: JSON.stringify({ force_new: false }) });
        const ed = r.result?.edited ? "zaktualizowano poprzednią wiadomość w miejscu" : "wysłano nową tablicę";
        showToast(`📲 Lista zakupów na Signal: ${ed}`);
        await loadShoppingTab();
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Overview independent period & scope controls (wait for explicit "Szukaj"; quick preset pills apply immediately!)
    $("#exp-ov-period-mode")?.addEventListener("change", () => {
      syncOverviewPeriodControls();
      highlightOverviewPreset("");
    });
    ["#exp-month-picker", "#exp-year-picker", "#exp-ov-date-from", "#exp-ov-date-to"].forEach((sel) => {
      $(sel)?.addEventListener("change", () => {
        highlightOverviewPreset("");
      });
    });
    const expOvSearchBar = _wireExplicit({
      controls: ["#exp-ov-period-mode", "#exp-month-picker", "#exp-year-picker", "#exp-ov-date-from", "#exp-ov-date-to", "#exp-filter-scope"],
      button: "#btn-exp-ov-search",
      target: ["#exp-kpi-cards", "#exp-categories-bars", "#exp-basket-analytics-box"],
      label: "⏳ Przeliczanie podsumowania…",
      onSearch: () => loadExpensesOverviewOnly(),
    });

    $("#exp-ov-presets")?.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-exp-preset]");
      if (!btn) return;
      expOvSearchBar.clearDirty();
      if (window.AlfredListKit?.withLoading) {
        window.AlfredListKit.withLoading(
          ["#exp-kpi-cards", "#exp-categories-bars", "#exp-basket-analytics-box"],
          () => applyOverviewPreset(btn.dataset.expPreset),
          { buttons: [btn], isChip: true, label: "⏳ Przeliczanie okresu…", minMs: 180 }
        );
      } else {
        applyOverviewPreset(btn.dataset.expPreset);
      }
    });

    $("#btn-exp-month-prev")?.addEventListener("click", () => {
      const el = $("#exp-month-picker");
      if (el) {
        if ($("#exp-ov-period-mode")) $("#exp-ov-period-mode").value = "month";
        el.value = shiftMonthIso(el.value || currentMonthIso(), -1);
        syncOverviewPeriodControls();
        highlightOverviewPreset(el.value === shiftMonthIso(currentMonthIso(), -1) ? "prev_month" : el.value === currentMonthIso() ? "cur_month" : "");
        expOvSearchBar.clearDirty();
        if (window.AlfredListKit?.withLoading) {
          window.AlfredListKit.withLoading(["#exp-kpi-cards", "#exp-categories-bars", "#exp-basket-analytics-box"], () => loadExpensesOverviewOnly(), { buttons: ["#btn-exp-month-prev"], label: "⏳ Przeładowywanie…", minMs: 160 });
        } else {
          loadExpensesOverviewOnly();
        }
      }
    });
    $("#btn-exp-month-next")?.addEventListener("click", () => {
      const el = $("#exp-month-picker");
      if (el) {
        if ($("#exp-ov-period-mode")) $("#exp-ov-period-mode").value = "month";
        el.value = shiftMonthIso(el.value || currentMonthIso(), 1);
        syncOverviewPeriodControls();
        highlightOverviewPreset(el.value === currentMonthIso() ? "cur_month" : el.value === shiftMonthIso(currentMonthIso(), -1) ? "prev_month" : "");
        expOvSearchBar.clearDirty();
        if (window.AlfredListKit?.withLoading) {
          window.AlfredListKit.withLoading(["#exp-kpi-cards", "#exp-categories-bars", "#exp-basket-analytics-box"], () => loadExpensesOverviewOnly(), { buttons: ["#btn-exp-month-next"], label: "⏳ Przeładowywanie…", minMs: 160 });
        } else {
          loadExpensesOverviewOnly();
        }
      }
    });
    $("#btn-exp-year-prev")?.addEventListener("click", () => {
      const el = $("#exp-year-picker");
      if (el) {
        if ($("#exp-ov-period-mode")) $("#exp-ov-period-mode").value = "year";
        const curY = Number(el.value || new Date().getFullYear());
        el.value = String(Math.max(2020, curY - 1));
        syncOverviewPeriodControls();
        highlightOverviewPreset(Number(el.value) === new Date().getFullYear() - 1 ? "prev_year" : Number(el.value) === new Date().getFullYear() ? "cur_year" : "");
        expOvSearchBar.clearDirty();
        if (window.AlfredListKit?.withLoading) {
          window.AlfredListKit.withLoading(["#exp-kpi-cards", "#exp-categories-bars", "#exp-basket-analytics-box"], () => loadExpensesOverviewOnly(), { buttons: ["#btn-exp-year-prev"], label: "⏳ Przeładowywanie…", minMs: 160 });
        } else {
          loadExpensesOverviewOnly();
        }
      }
    });
    $("#btn-exp-year-next")?.addEventListener("click", () => {
      const el = $("#exp-year-picker");
      if (el) {
        if ($("#exp-ov-period-mode")) $("#exp-ov-period-mode").value = "year";
        const curY = Number(el.value || new Date().getFullYear());
        el.value = String(Math.min(2035, curY + 1));
        syncOverviewPeriodControls();
        highlightOverviewPreset(Number(el.value) === new Date().getFullYear() ? "cur_year" : Number(el.value) === new Date().getFullYear() - 1 ? "prev_year" : "");
        expOvSearchBar.clearDirty();
        if (window.AlfredListKit?.withLoading) {
          window.AlfredListKit.withLoading(["#exp-kpi-cards", "#exp-categories-bars", "#exp-basket-analytics-box"], () => loadExpensesOverviewOnly(), { buttons: ["#btn-exp-year-next"], label: "⏳ Przeładowywanie…", minMs: 160 });
        } else {
          loadExpensesOverviewOnly();
        }
      }
    });

    // Purchases, Bills & Vehicles independent filters (explicit "Szukaj")
    _wireExplicit({
      controls: ["#exp-filter-section", "#exp-single-filter-scope", "#exp-filter-cat", "#exp-filter-doc-type", "#exp-filter-payer", "#exp-filter-ben", "#exp-filter-source"],
      button: "#btn-exp-single-search",
      target: ["#exp-single-filter-summary", "#expenses-single-tbody"],
      label: "⏳ Wyszukiwanie zakupów i wydatków…",
      onSearch: () => loadSingleExpensesOnly(),
    });
    _wireExplicit({
      controls: ["#rec-filter-payer", "#rec-filter-ben", "#rec-filter-type"],
      button: "#btn-rec-filter-search",
      target: "#expenses-recurring-tbody",
      label: "⏳ Filtrowanie opłat…",
      onSearch: () => {
        if (expensesCache) renderRecurringExpensesTable(expensesCache);
      },
    });
    _wireExplicit({
      controls: ["#veh-filter-vehicle", "#veh-filter-type", "#veh-filter-payer", "#veh-filter-scope"],
      button: "#btn-veh-filter-search",
      target: ["#exp-vehicles-filter-summary", "#expenses-vehicles-tbody"],
      label: "⏳ Wyszukiwanie kosztów pojazdów…",
      onSearch: () => loadVehiclesPanel(),
    });

    // Bills history role filter pills (Wszystkie / Rozliczenia / Prognozy / Stałe i inne)
    $("#bills-history-role-pills")?.addEventListener("click", (e) => {
      const btn = e.target.closest?.("[data-bills-role]");
      if (!btn) return;
      billsHistoryRoleFilter = btn.getAttribute("data-bills-role") || "all";
      if (expensesCache) renderBillsHistoryTable(expensesCache);
    });

    // Utilities / Media Analytics UI bindings
    $("#util-type-pills")?.addEventListener("click", (e) => {
      const btn = e.target.closest?.("[data-util-type]");
      if (!btn) return;
      utilitiesUiState.utilityType = btn.getAttribute("data-util-type") || "gas";
      utilitiesUiState.agreementNumber = "";
      utilitiesUiState.selectedMonth = "";
      _syncUtilTypeAndMetricPills(null);
      loadUtilitiesPanel();
    });
    $("#util-meter-select")?.addEventListener("change", () => {
      utilitiesUiState.agreementNumber = $("#util-meter-select")?.value || "";
      utilitiesUiState.selectedMonth = "";
      loadUtilitiesPanel();
    });
    $("#util-period-pills")?.addEventListener("click", (e) => {
      const btn = e.target.closest?.("[data-util-period]");
      if (!btn) return;
      utilitiesUiState.periodMode = btn.getAttribute("data-util-period") || "rolling_12m";
      utilitiesUiState.selectedMonth = "";
      loadUtilitiesPanel();
    });
    $("#util-year-select")?.addEventListener("change", () => {
      utilitiesUiState.year = $("#util-year-select")?.value || "";
      utilitiesUiState.periodMode = "year";
      utilitiesUiState.selectedMonth = "";
      loadUtilitiesPanel();
    });
    $("#util-metric-pills")?.addEventListener("click", (e) => {
      const btn = e.target.closest?.("[data-util-metric]");
      if (!btn || btn.disabled || btn.classList.contains("is-disabled")) return;
      const m = btn.getAttribute("data-util-metric") || "cost_pln";
      const allowed = _getAllowedUtilMetrics(utilitiesUiState.utilityType || "gas", utilitiesCache);
      if (!allowed.includes(m)) return;
      utilitiesUiState.metric = m;
      renderUtilitiesPanel();
    });
    $("#util-opt-forecasts")?.addEventListener("change", () => loadUtilitiesPanel());
    $("#util-opt-interest")?.addEventListener("change", () => loadUtilitiesPanel());
    $("#util-alloc-mode")?.addEventListener("change", () => loadUtilitiesPanel());
    $("#btn-util-clear-month")?.addEventListener("click", () => {
      utilitiesUiState.selectedMonth = "";
      if (utilitiesCache) {
        renderUtilitiesShadowChart(utilitiesCache);
        renderUtilitiesInvoicesTable(utilitiesCache);
      }
    });
    $("#btn-util-sync-myorlen")?.addEventListener("click", async () => {
      const ut = utilitiesUiState.utilityType || "gas";
      const myAccs = Array.isArray(utilitiesCache?.myorlen_accounts) ? utilitiesCache.myorlen_accounts : [];
      const tauAccs = Array.isArray(utilitiesCache?.tauron_accounts) ? utilitiesCache.tauron_accounts : [];
      const accs = ut === "electricity" ? tauAccs : (ut === "gas" ? myAccs : [...myAccs, ...tauAccs]);
      const provName = ut === "electricity" ? "Mój TAURON" : (ut === "gas" ? "eBOK myORLEN" : "mediów (myORLEN / Mój TAURON)");
      if (!accs.length) {
        if (typeof window.switchTab === "function") window.switchTab("accounts", "connect");
        if (ut === "electricity" && $("#er-provider")) {
          $("#er-provider").value = "tauron";
          $("#er-provider").dispatchEvent(new Event("change"));
        }
        showToast(`Podłącz najpierw konto ${provName} w sekcji Połączone konta`, true);
        return;
      }
      const btn = $("#btn-util-sync-myorlen");
      if (btn) btn.disabled = true;
      try {
        const ids = accs.map((a) => Number(a.account_id)).filter(Boolean);
        const r = await apiJson("/api/expenses/ereceipts/sync", {
          method: "POST",
          body: JSON.stringify({ force: true, days: 0, account_ids: ids }),
        });
        const upd = (r.results || []).reduce((s, x) => s + Number(x.updated_existing || 0), 0);
        const preN = Number(r.auto_booked_prepaid_count || 0);
        const pendN = Number(r.pending_forecasts_count || 0);
        const ico = ut === "electricity" ? "⚡" : (ut === "gas" ? "🔥" : "🔄");
        const preBit = preN ? `, auto-zaksięgowano prognoz do przodu: ${preN}` : "";
        const pendBit = pendN ? `, oczekujących prognoz: ${pendN}` : "";
        showToast(`${ico} Zsynchronizowano ${provName}: nowe ${r.saved_new || 0}${preBit}${upd ? `, zaktualizowano ${upd}` : ""}${pendBit}`);
        await Promise.all([loadUtilitiesPanel(), loadExpensesTab()]);
      } catch (err) {
        showToast(err.message || `Nie udało się zsynchronizować ${provName}`, true);
      } finally {
        if (btn) btn.disabled = false;
      }
    });

    $("#btn-exp-export-csv")?.addEventListener("click", () => exportExpensesCsv("overview"));
    $("#btn-exp-export-csv-single")?.addEventListener("click", () => exportExpensesCsv("single"));
    $("#btn-bills-export-csv")?.addEventListener("click", () => exportExpensesCsv("bills"));
    $("#btn-veh-export-csv")?.addEventListener("click", () => exportExpensesCsv("vehicles"));

    // Add Expense / Scan mode selector & contextual toggles
    $("#exp-add-mode-bar")?.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-add-mode]");
      if (!btn) return;
      setAddExpenseMode(btn.dataset.addMode, { syncDropzone: true });
    });
    $("#exp-add-bill-schedule")?.addEventListener("change", () => {
      const on = !!$("#exp-add-bill-schedule")?.checked;
      $("#exp-add-bill-remind-wrap")?.classList.toggle("hidden", !on);
      setAddExpenseMode("bill_onetime", { keepDefaults: true });
    });
    $("#btn-exp-add-new-vehicle")?.addEventListener("click", () => openVehicleEditModal(null));
    $("#btn-veh-add-open")?.addEventListener("click", () => openVehicleEditModal(null));
    $("#exp-edit-section")?.addEventListener("change", syncEditExpenseVehicleFieldsVisibility);
    $("#exp-edit-vehicle-id")?.addEventListener("change", syncEditExpenseVehicleFieldsVisibility);

    // Receipt OCR global engine settings (Panel Admina + Signal)
    async function saveReceiptOcrSettings() {
      try {
        const eng = $("#exp-receipt-ocr-engine")?.value || "gemini_fallback_local";
        const vLoc = !!$("#exp-receipt-vault-local")?.checked;
        await apiJson("/api/expenses/receipt/ocr-config", {
          method: "POST",
          body: JSON.stringify({ engine: eng, vault_local_only: vLoc }),
        });
        showToast("⚙️ Zapisano ustawienia silnika OCR dokumentów (Panel + Signal)");
      } catch (err) {
        showToast(err.message, true);
      }
    }
    $("#exp-receipt-ocr-engine")?.addEventListener("change", saveReceiptOcrSettings);
    $("#exp-receipt-vault-local")?.addEventListener("change", saveReceiptOcrSettings);

    // Document / Receipt upload dropzone (browse, drag & drop, clipboard paste)
    const dropzone = $("#exp-receipt-dropzone");
    const recFileInp = $("#exp-receipt-file");
    $("#btn-exp-receipt-browse")?.addEventListener("click", () => recFileInp?.click());
    dropzone?.addEventListener("click", () => recFileInp?.click());
    recFileInp?.addEventListener("change", async () => {
      const f = recFileInp.files?.[0];
      recFileInp.value = "";
      if (f) await handleReceiptFileUpload(f);
    });
    dropzone?.addEventListener("dragover", (e) => {
      e.preventDefault();
      dropzone.style.borderColor = "var(--accent)";
    });
    dropzone?.addEventListener("dragleave", () => {
      dropzone.style.borderColor = "var(--border)";
    });
    dropzone?.addEventListener("drop", async (e) => {
      e.preventDefault();
      dropzone.style.borderColor = "var(--border)";
      const f = e.dataTransfer?.files?.[0];
      if (f) await handleReceiptFileUpload(f);
    });
    document.addEventListener("paste", async (e) => {
      const expTab = $("#tab-expenses");
      const addSub = $("#subpanel-expenses-add");
      if (!expTab?.classList.contains("active") || !addSub?.classList.contains("active")) return;
      const items = e.clipboardData?.items || [];
      for (const it of items) {
        if (it.type && (it.type.startsWith("image/") || it.type === "application/pdf")) {
          const f = it.getAsFile();
          if (f) {
            e.preventDefault();
            await handleReceiptFileUpload(f);
            break;
          }
        }
      }
    });
    $("#btn-exp-add-receipt-clear")?.addEventListener("click", clearPendingReceiptAttachment);

    $("#exp-add-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const recUri = ($("#exp-add-receipt-uri")?.value || "").trim() || null;
        const sec = $("#exp-add-section")?.value || "purchases";
        const docType = $("#exp-add-doc-type")?.value || (recUri ? "receipt" : "manual");
        const docNum = ($("#exp-add-doc-number")?.value || "").trim();
        const isScheduledOnceBill = activeAddMode === "bill_onetime" && !!$("#exp-add-bill-schedule")?.checked;

        const splitRes = payerSplitControllers.expAdd
          ? payerSplitControllers.expAdd.getPayload()
          : { ok: true, paid_by: $("#exp-add-payer")?.value || "przemek", payer_splits: [] };
        if (!splitRes.ok) {
          showToast(splitRes.error || "Sprawdź podział płatników", true);
          return;
        }

        if (isScheduledOnceBill) {
          const res = await apiJson("/api/expenses/recurring/add", {
            method: "POST",
            body: JSON.stringify({
              title: ($("#exp-add-title")?.value || "").trim(),
              amount: ($("#exp-add-amount")?.value || "").trim() || null,
              is_variable_amount: !($("#exp-add-amount")?.value || "").trim(),
              currency: $("#exp-add-currency")?.value || "PLN",
              category: $("#exp-add-cat")?.value || "dom i rachunki",
              merchant: ($("#exp-add-merchant")?.value || "").trim(),
              cadence: "once",
              next_due_date: $("#exp-add-date")?.value || todayIso(),
              paid_by: splitRes.paid_by,
              payer_splits: splitRes.payer_splits,
              beneficiary: $("#exp-add-ben")?.value || "dom",
              scope: $("#exp-add-scope")?.value || "HOUSEHOLD",
              auto_log: false,
              remind_days_before: Number($("#exp-add-bill-remind")?.value || 3),
              notes: ($("#exp-add-notes")?.value || "").trim(),
            }),
          });
          showToast(`📅 Zaplanowano jednorazową opłatę: ${res.recurring?.title || ""}`);
          const ls = $("#exp-add-last-saved");
          if (ls) ls.innerHTML = `<div class="alert alert-ok">✅ Zaplanowano jednorazową opłatę <strong>${esc(res.recurring?.title || "")}</strong> (termin ${esc(fmtDateOnly(res.recurring?.next_due_date))}). <button type="button" class="btn btn-secondary btn-xs" onclick="switchTab('expenses','recurring')">Przejdź do Opłat →</button></div>`;
        } else {
          const srcVal =
            docType === "invoice"
              ? "invoice"
              : docType === "payment_confirmation"
              ? "payment_confirmation"
              : sec === "bills"
              ? "bill_onetime"
              : recUri
              ? "receipt"
              : "manual";
          const payload = {
            title: ($("#exp-add-title")?.value || "").trim(),
            amount: ($("#exp-add-amount")?.value || "").trim(),
            currency: $("#exp-add-currency")?.value || "PLN",
            category: $("#exp-add-cat")?.value || "",
            merchant: ($("#exp-add-merchant")?.value || "").trim(),
            paid_by: splitRes.paid_by,
            payer_splits: splitRes.payer_splits,
            beneficiary: $("#exp-add-ben")?.value || "wspolne",
            expense_date: $("#exp-add-date")?.value || todayIso(),
            scope: $("#exp-add-scope")?.value || "HOUSEHOLD",
            source: srcVal,
            expense_section: sec,
            document_type: docType,
            document_number: docNum,
            receipt_asset_uri: recUri,
            items: pendingReceiptItems.length ? pendingReceiptItems : undefined,
            notes: ($("#exp-add-notes")?.value || "").trim(),
          };
          if (sec === "vehicles") {
            payload.vehicle_id = $("#exp-add-vehicle-id")?.value || null;
            payload.vehicle_expense_type = $("#exp-add-vehicle-type")?.value || "other";
            payload.odometer_km = ($("#exp-add-odometer")?.value || "").trim() || null;
            payload.fuel_liters = ($("#exp-add-fuel-liters")?.value || "").trim() || null;
            payload.valid_until = ($("#exp-add-valid-until")?.value || "").trim() || null;
          }
          const res = await apiJson("/api/expenses/add", {
            method: "POST",
            body: JSON.stringify(payload),
          });
          const destSub = sec === "vehicles" ? "vehicles" : sec === "bills" ? "recurring" : "single";
          const destLbl = SECTION_LABELS[sec] || "Zakupy i wydatki";
          showToast(`✅ Zapisano w ${destLbl}`);
          const ls = $("#exp-add-last-saved");
          if (ls && res.expense) {
            ls.innerHTML = `<div class="alert alert-ok">✅ Zapisano #${res.expense.expense_id}: <strong>${esc(res.expense.title)}</strong> (${fmtPln(res.expense.amount, res.expense.currency)}) w <strong>${esc(destLbl)}</strong>. <button type="button" class="btn btn-secondary btn-xs" onclick="switchTab('expenses','${destSub}')">Zobacz w ${esc(destLbl)} →</button></div>`;
          }
        }
        $("#exp-add-title").value = "";
        $("#exp-add-amount").value = "";
        if ($("#exp-add-merchant")) $("#exp-add-merchant").value = "";
        if ($("#exp-add-doc-number")) $("#exp-add-doc-number").value = "";
        if ($("#exp-add-notes")) $("#exp-add-notes").value = "";
        if ($("#exp-add-odometer")) $("#exp-add-odometer").value = "";
        if ($("#exp-add-fuel-liters")) $("#exp-add-fuel-liters").value = "";
        if ($("#exp-add-valid-until")) $("#exp-add-valid-until").value = "";
        clearPendingReceiptAttachment();
        payerSplitControllers.expAdd?.reset($("#exp-add-payer")?.value || null);
        await loadExpensesTab();
      } catch (err) {
        showToast(err.message, true);
      }
    });

    $("#rec-add-variable")?.addEventListener("change", () => syncRecVariableInputs("rec-add"));
    $("#rec-add-cadence")?.addEventListener("change", () => syncRecVariableInputs("rec-add"));
    $("#rec-edit-variable")?.addEventListener("change", () => syncRecVariableInputs("rec-edit"));
    $("#rec-edit-cadence")?.addEventListener("change", () => syncRecVariableInputs("rec-edit"));

    $("#rec-add-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const cad = $("#rec-add-cadence")?.value || "monthly";
        const splitRes = payerSplitControllers.recAdd
          ? payerSplitControllers.recAdd.getPayload()
          : { ok: true, paid_by: $("#rec-add-payer")?.value || "przemek", payer_splits: [] };
        if (!splitRes.ok) {
          showToast(splitRes.error || "Sprawdź podział płatników", true);
          return;
        }
        const isVar = !!$("#rec-add-variable")?.checked || !($("#rec-add-amount")?.value || "").trim();
        const res = await apiJson("/api/expenses/recurring/add", {
          method: "POST",
          body: JSON.stringify({
            title: ($("#rec-add-title")?.value || "").trim(),
            is_variable_amount: isVar,
            amount: isVar ? null : ($("#rec-add-amount")?.value || "").trim(),
            currency: $("#rec-add-currency")?.value || "PLN",
            category: $("#rec-add-cat")?.value || "dom i rachunki",
            merchant: ($("#rec-add-merchant")?.value || "").trim(),
            cadence: cad,
            interval_count: Number($("#rec-add-interval")?.value || 1),
            day_of_month: ($("#rec-add-dom")?.value || "").trim() || null,
            next_due_date: ($("#rec-add-due-date")?.value || "").trim() || null,
            vehicle_id: ($("#rec-add-vehicle-id")?.value || "").trim() || null,
            paid_by: splitRes.paid_by,
            payer_splits: splitRes.payer_splits,
            beneficiary: $("#rec-add-ben")?.value || "dom",
            scope: $("#rec-add-scope")?.value || "HOUSEHOLD",
            auto_log: (isVar || cad === "once") ? false : !!$("#rec-add-autolog")?.checked,
            remind_days_before: Number($("#rec-add-remind")?.value || 3),
            notes: ($("#rec-add-notes")?.value || "").trim(),
          }),
        });
        $("#rec-add-title").value = "";
        $("#rec-add-amount").value = "";
        if ($("#rec-add-variable")) $("#rec-add-variable").checked = false;
        syncRecVariableInputs("rec-add");
        if ($("#rec-add-merchant")) $("#rec-add-merchant").value = "";
        if ($("#rec-add-notes")) $("#rec-add-notes").value = "";
        payerSplitControllers.recAdd?.reset($("#rec-add-payer")?.value || null);
        showToast(cad === "once" ? "1️⃣ Dodano jednorazową opłatę do harmonogramu" : "🔁 Dodano opłatę cykliczną");
        const ls = $("#exp-add-last-saved");
        if (ls && res.recurring) {
          ls.innerHTML = `<div class="alert alert-ok">✅ Dodano opłatę <strong>${esc(res.recurring.title)}</strong> (${esc(CADENCE_LABELS[res.recurring.cadence] || res.recurring.cadence)} • termin ${esc(fmtDateOnly(res.recurring.next_due_date))}). <button type="button" class="btn btn-secondary btn-xs" onclick="switchTab('expenses','recurring')">Przejdź do Opłat →</button></div>`;
        }
        await loadExpensesTab();
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Modal wiring: Edit Single Expense (backdrop click handled globally in app.js with drag-protection)
    const closeExpModal = () => $("#expense-edit-modal")?.classList.add("hidden");
    $("#btn-exp-edit-close")?.addEventListener("click", closeExpModal);
    $("#btn-exp-edit-cancel")?.addEventListener("click", closeExpModal);
    $("#btn-exp-edit-receipt-upload")?.addEventListener("click", () => $("#exp-edit-receipt-file")?.click());
    $("#btn-exp-edit-receipt-remove")?.addEventListener("click", () => {
      $("#exp-edit-receipt-uri").value = "";
      updateEditReceiptInfo("");
    });
    $("#exp-edit-receipt-file")?.addEventListener("change", async () => {
      const f = $("#exp-edit-receipt-file").files?.[0];
      $("#exp-edit-receipt-file").value = "";
      if (!f) return;
      try {
        showToast("📎 Przesyłanie dokumentu…");
        const dataUrl = await readFileAsDataUrl(f);
        const r = await apiJson("/api/expenses/receipt/parse", {
          method: "POST",
          body: JSON.stringify({
            image_b64: dataUrl,
            filename: f.name || "dokument.jpg",
            mime: f.type || (String(f.name || "").toLowerCase().endsWith(".pdf") ? "application/pdf" : "image/jpeg"),
            run_ocr: false,
            auto_save: false,
          }),
        });
        const uri = r.asset?.local_uri || "";
        $("#exp-edit-receipt-uri").value = uri;
        updateEditReceiptInfo(uri);
        showToast("📎 Załączono nowy dokument (kliknij Zapisz wydatek)");
      } catch (err) {
        showToast(err.message, true);
      }
    });
    $("#btn-exp-edit-item-add")?.addEventListener("click", () => {
      const cur = collectEditExpenseItems();
      cur.push({ name: "", quantity: 1, unit: "szt.", unit_price: null, discount: 0, amount: null });
      renderEditExpenseItemsRows(cur);
      const inputs = $("#exp-edit-items-wrap")?.querySelectorAll(".exp-it-name");
      if (inputs && inputs.length) inputs[inputs.length - 1].focus();
    });
    $("#exp-edit-items-wrap")?.addEventListener("click", (e) => {
      const delBtn = e.target.closest(".exp-it-del");
      if (!delBtn) return;
      delBtn.closest(".exp-edit-item-row")?.remove();
      const cnt = $("#exp-edit-items-wrap")?.querySelectorAll(".exp-edit-item-row").length || 0;
      if ($("#exp-edit-items-cnt")) $("#exp-edit-items-cnt").textContent = `${cnt} poz.`;
      if (!cnt) renderEditExpenseItemsRows([]);
    });
    $("#exp-receipt-preview")?.addEventListener("click", (e) => {
      const edBtn = e.target.closest("[data-exp-edit]");
      if (edBtn) openExpenseEditModal(edBtn.getAttribute("data-exp-edit"));
    });
    $("#expense-edit-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const splitRes = payerSplitControllers.expEdit
          ? payerSplitControllers.expEdit.getPayload()
          : { ok: true, paid_by: $("#exp-edit-payer").value || "przemek", payer_splits: [] };
        if (!splitRes.ok) {
          showToast(splitRes.error || "Sprawdź podział płatników", true);
          return;
        }
        await apiJson("/api/expenses/update", {
          method: "POST",
          body: JSON.stringify({
            expense_id: Number($("#exp-edit-id").value),
            title: ($("#exp-edit-title").value || "").trim(),
            expense_section: $("#exp-edit-section")?.value || "purchases",
            document_type: $("#exp-edit-doc-type")?.value || "manual",
            document_number: ($("#exp-edit-doc-number")?.value || "").trim(),
            amount: ($("#exp-edit-amount").value || "").trim(),
            currency: $("#exp-edit-currency").value || "PLN",
            category: $("#exp-edit-cat").value || "inne",
            merchant: ($("#exp-edit-merchant").value || "").trim(),
            paid_by: splitRes.paid_by,
            payer_splits: splitRes.payer_splits,
            beneficiary: $("#exp-edit-ben").value || "wspolne",
            expense_date: $("#exp-edit-date").value || todayIso(),
            scope: $("#exp-edit-scope").value || "HOUSEHOLD",
            vehicle_id: ($("#exp-edit-vehicle-id")?.value || "").trim() || null,
            vehicle_expense_type: ($("#exp-edit-vehicle-type")?.value || "").trim(),
            odometer_km: ($("#exp-edit-odometer")?.value || "").trim() || null,
            fuel_liters: ($("#exp-edit-fuel-liters")?.value || "").trim() || null,
            valid_until: ($("#exp-edit-valid-until")?.value || "").trim() || null,
            notes: ($("#exp-edit-notes").value || "").trim(),
            receipt_asset_uri: ($("#exp-edit-receipt-uri").value || "").trim() || null,
            items: collectEditExpenseItems(),
          }),
        });
        closeExpModal();
        showToast("💾 Zapisano zmiany w wydatku");
        await loadExpensesTab();
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Modal wiring: Edit Bill / Recurring Expense
    const closeRecModal = () => $("#recurring-edit-modal")?.classList.add("hidden");
    $("#btn-rec-edit-close")?.addEventListener("click", closeRecModal);
    $("#btn-rec-edit-cancel")?.addEventListener("click", closeRecModal);
    $("#recurring-edit-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const cad = $("#rec-edit-cadence").value || "monthly";
        const splitRes = payerSplitControllers.recEdit
          ? payerSplitControllers.recEdit.getPayload()
          : { ok: true, paid_by: $("#rec-edit-payer").value || "przemek", payer_splits: [] };
        if (!splitRes.ok) {
          showToast(splitRes.error || "Sprawdź podział płatników", true);
          return;
        }
        const isVar = !!$("#rec-edit-variable").checked || !($("#rec-edit-amount").value || "").trim();
        const typedAmt = _parseRateNum($("#rec-edit-amount").value);
        const amtChanged = !isVar && cad !== "once" && typedAmt != null && recEditRateCtx.origAmount != null && Math.abs(typedAmt - recEditRateCtx.origAmount) >= 0.005;
        const payload = {
          recurring_id: Number($("#rec-edit-id").value),
          title: ($("#rec-edit-title").value || "").trim(),
          is_variable_amount: isVar,
          amount: isVar ? null : ($("#rec-edit-amount").value || "").trim(),
          currency: $("#rec-edit-currency").value || "PLN",
          category: $("#rec-edit-cat").value || "dom i rachunki",
          merchant: ($("#rec-edit-merchant").value || "").trim(),
          paid_by: splitRes.paid_by,
          payer_splits: splitRes.payer_splits,
          beneficiary: $("#rec-edit-ben").value || "dom",
          cadence: cad,
          interval_count: Number($("#rec-edit-interval").value || 1),
          day_of_month: ($("#rec-edit-dom").value || "").trim() || null,
          start_date: $("#rec-edit-start-date").value || null,
          next_due_date: $("#rec-edit-next-due").value || null,
          end_date: ($("#rec-edit-end-date").value || "").trim() || null,
          vehicle_id: ($("#rec-edit-vehicle-id")?.value || "").trim() || null,
          vehicle_expense_type: ($("#rec-edit-vehicle-type")?.value || "").trim(),
          scope: $("#rec-edit-scope").value || "HOUSEHOLD",
          remind_days_before: Number($("#rec-edit-remind").value || 0),
          auto_log: (isVar || cad === "once") ? false : !!$("#rec-edit-autolog").checked,
          active: !!$("#rec-edit-active").checked,
          notes: ($("#rec-edit-notes").value || "").trim(),
        };
        if (amtChanged) {
          const effFrom = ($("#rec-edit-amount-eff-from")?.value || "").trim();
          if (effFrom) payload.amount_effective_from = effFrom;
          const chgNote = ($("#rec-edit-amount-note")?.value || "").trim();
          if (chgNote) payload.amount_change_note = chgNote;
        }
        if (recEditRateCtx.historyDirty && !isVar && cad !== "once") {
          payload.amount_history = collectRecEditHistoryDraft();
        }
        const res = await apiJson("/api/expenses/recurring/update", {
          method: "POST",
          body: JSON.stringify(payload),
        });
        closeRecModal();
        const preservedCnt = Number(res?.recurring?.preserved_booked_count || 0);
        showToast(
          (amtChanged || recEditRateCtx.historyDirty) && preservedCnt > 0
            ? `💾 Zapisano opłatę (już zaksięgowane wpisy: ${preservedCnt} szt. — bez zmian)`
            : "💾 Zapisano zmiany w opłacie"
        );
        await loadExpensesTab();
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Modal wiring: Add / Edit Vehicle
    const closeVehModal = () => $("#vehicle-edit-modal")?.classList.add("hidden");
    $("#btn-veh-edit-close")?.addEventListener("click", closeVehModal);
    $("#btn-veh-edit-cancel")?.addEventListener("click", closeVehModal);
    $("#vehicle-edit-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const vid = Number($("#veh-edit-id").value || 0);
        const body = {
          name: ($("#veh-edit-name").value || "").trim(),
          vehicle_type: $("#veh-edit-type").value || "car",
          make: ($("#veh-edit-make").value || "").trim(),
          model: ($("#veh-edit-model").value || "").trim(),
          year: ($("#veh-edit-year").value || "").trim() || null,
          license_plate: ($("#veh-edit-plate").value || "").trim(),
          fuel_type: $("#veh-edit-fuel").value || "PB95",
          current_odometer_km: ($("#veh-edit-odometer").value || "").trim() || null,
          insurance_valid_until: ($("#veh-edit-insurance-until").value || "").trim() || null,
          inspection_valid_until: ($("#veh-edit-inspection-until").value || "").trim() || null,
          owner_id: $("#veh-edit-owner").value || "wspolne",
          scope: $("#veh-edit-scope").value || "HOUSEHOLD",
          vin: ($("#veh-edit-vin").value || "").trim(),
          notes: ($("#veh-edit-notes").value || "").trim(),
        };
        const res = vid
          ? await apiJson("/api/expenses/vehicles/update", { method: "POST", body: JSON.stringify({ vehicle_id: vid, ...body }) })
          : await apiJson("/api/expenses/vehicles/add", { method: "POST", body: JSON.stringify(body) });
        closeVehModal();
        showToast(vid ? "💾 Zaktualizowano pojazd" : `🚗 Dodano pojazd: ${res.vehicle?.name || body.name}`);
        await loadVehiclesPanel();
        if (!vid && res.vehicle?.vehicle_id && $("#exp-add-vehicle-id")) {
          $("#exp-add-vehicle-id").value = String(res.vehicle.vehicle_id);
        }
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Modal wiring: Log Recurring Occurrence Now
    const closeLogModal = () => $("#recurring-log-modal")?.classList.add("hidden");
    $("#btn-rec-log-close")?.addEventListener("click", closeLogModal);
    $("#btn-rec-log-cancel")?.addEventListener("click", closeLogModal);
    $("#recurring-log-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const splitRes = payerSplitControllers.recLog
          ? payerSplitControllers.recLog.getPayload()
          : { ok: true, paid_by: $("#rec-log-payer").value || "przemek", payer_splits: [] };
        if (!splitRes.ok) {
          showToast(splitRes.error || "Sprawdź podział płatników", true);
          return;
        }
        const updRule = !!$("#rec-log-update-rule")?.checked;
        const res = await apiJson("/api/expenses/recurring/log-now", {
          method: "POST",
          body: JSON.stringify({
            recurring_id: Number($("#rec-log-id").value),
            amount: ($("#rec-log-amount").value || "").trim(),
            expense_date: $("#rec-log-date").value || todayIso(),
            paid_by: splitRes.paid_by,
            payer_splits: splitRes.payer_splits,
            beneficiary: $("#rec-log-ben").value || "dom",
            notes: ($("#rec-log-notes").value || "").trim(),
            update_rule_amount: updRule,
          }),
        });
        closeLogModal();
        showToast(
          res.active
            ? `💸 Zaksięgowano opłatę${res.rule_amount_updated ? " i zaktualizowano stawkę na przyszłość" : ""} (kolejny termin: ${fmtDateOnly(res.next_due_date)})`
            : "✅ Zaksięgowano i zakończono jednorazową opłatę"
        );
        await loadExpensesTab();
      } catch (err) {
        showToast(err.message, true);
      }
    });

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        closeExpModal();
        closeRecModal();
        closeLogModal();
        closeBackfillModal();
        closeVehModal();
      }
    });

    // Fixed Recurring Bills Backfill Modal
    function closeBackfillModal() {
      $("#recurring-backfill-modal")?.classList.add("hidden");
    }

    function applyRecBackfillPreset(preset) {
      const now = new Date();
      const pad = (n) => String(n).padStart(2, "0");
      const toIso = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
      let fromD = new Date(now.getFullYear(), 0, 1);
      let toD = new Date(now.getFullYear(), now.getMonth(), now.getDate());
      if (preset === "3m") fromD = new Date(now.getFullYear(), now.getMonth() - 3, 1);
      else if (preset === "6m") fromD = new Date(now.getFullYear(), now.getMonth() - 6, 1);
      else if (preset === "12m") fromD = new Date(now.getFullYear(), now.getMonth() - 12, 1);
      else if (preset === "ytd") fromD = new Date(now.getFullYear(), 0, 1);
      else if (preset === "prev_year") {
        fromD = new Date(now.getFullYear() - 1, 0, 1);
        toD = new Date(now.getFullYear() - 1, 11, 31);
      }
      if ($("#rec-bf-from")) $("#rec-bf-from").value = toIso(fromD);
      if ($("#rec-bf-to")) $("#rec-bf-to").value = toIso(toD);
    }

    function renderRecBackfillChecklist(preselectIds = null) {
      const box = $("#rec-bf-rules-list");
      const note = $("#rec-bf-var-note");
      if (!box) return;
      const includeInact = !!$("#rec-bf-include-inactive")?.checked;
      const allRecs = Array.isArray(expensesCache?.recurring) ? expensesCache.recurring : [];
      const fixed = allRecs.filter((r) => r.cadence !== "once" && !r.is_one_time && !r.is_variable_amount && r.amount != null && (includeInact || r.active !== false));
      const varCnt = allRecs.filter((r) => r.is_variable_amount && r.active !== false).length;
      if (note) {
        note.textContent = varCnt > 0
          ? `ℹ️ Pominięto ${varCnt} opłat zmiennych (np. gaz/prąd — wymagają rzeczywistych kwot z faktur, np. przez integrację eBOK myORLEN).`
          : "";
      }
      if (!fixed.length) {
        box.innerHTML = '<div class="muted-note">Brak stałych opłat cyklicznych do zaksięgowania wstecz.</div>';
        return;
      }
      const prevChecked = new Set(Array.from(box.querySelectorAll(".rec-bf-chk:checked")).map((c) => Number(c.value)));
      const useSet = preselectIds ? new Set(preselectIds.map(Number)) : (prevChecked.size ? prevChecked : new Set(fixed.map((r) => Number(r.recurring_id))));
      box.innerHTML = fixed
        .map((r) => {
          const rid = Number(r.recurring_id);
          const chk = useSet.has(rid) ? "checked" : "";
          const cadLbl = CADENCE_LABELS[r.cadence] || r.cadence;
          const dom = r.day_of_month ? `, dzień ${r.day_of_month}.` : "";
          const hasHist = Array.isArray(r.amount_history) && r.amount_history.length > 1;
          return `<div style="display:flex;align-items:center;gap:8px;font-size:12.5px">
            <label style="display:flex;align-items:center;gap:8px;cursor:pointer;flex:1;min-width:0">
              <input type="checkbox" class="rec-bf-chk" value="${rid}" ${chk} />
              <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap"><strong>${esc(r.title)}</strong>${r.active === false ? ' <span class="pill pill-muted" style="font-size:10px">wstrzymana</span>' : ""}${hasHist ? ' <span class="pill pill-blue" style="font-size:10px" title="Używa historii stawek wg daty każdego miesiąca">📈 historia</span>' : ""}</span>
            </label>
            <input type="text" class="rec-bf-amt-override" data-rid="${rid}" placeholder="${esc(r.amount != null ? String(r.amount) : "")}" title="Opcjonalna inna kwota tylko dla brakujących miesięcy w tym backfillu (puste = wg historii stawek / bieżącej kwoty; nie zmienia reguły ani już zaksięgowanych wpisów)" />
            <span class="muted-note" style="font-size:11px;white-space:nowrap">${esc(cadLbl)}${esc(dom)}</span>
          </div>`;
        })
        .join("");
    }

    function openBackfillModal(singleRecurringId = null) {
      if (!$("#rec-bf-from")?.value || !$("#rec-bf-to")?.value) {
        applyRecBackfillPreset("ytd");
      }
      if ($("#rec-bf-preview")) $("#rec-bf-preview").innerHTML = "";
      renderRecBackfillChecklist(singleRecurringId ? [Number(singleRecurringId)] : null);
      $("#recurring-backfill-modal")?.classList.remove("hidden");
    }

    async function runRecBackfill(dryRun) {
      const box = $("#rec-bf-preview");
      const df = ($("#rec-bf-from")?.value || "").trim();
      const dtEnd = ($("#rec-bf-to")?.value || "").trim();
      const ids = Array.from(document.querySelectorAll("#rec-bf-rules-list .rec-bf-chk:checked")).map((c) => Number(c.value));
      if (!df || !dtEnd) {
        if (box) box.innerHTML = '<div class="alert alert-err">❌ Wybierz zakres dat (Od i Do).</div>';
        return;
      }
      if (!ids.length) {
        if (box) box.innerHTML = '<div class="alert alert-err">❌ Zaznacz co najmniej jedną stałą opłatę.</div>';
        return;
      }
      const btnP = $("#btn-rec-bf-preview");
      const btnR = $("#btn-rec-bf-run");
      if (btnP) btnP.disabled = true;
      if (btnR) btnR.disabled = true;
      if (box) box.innerHTML = `<div class="muted-note">⏳ ${dryRun ? "Obliczam podgląd…" : "Księguję stałe opłaty wstecz…"}</div>`;
      const amountOverrides = {};
      document.querySelectorAll("#rec-bf-rules-list .rec-bf-amt-override").forEach((inp) => {
        const rid = Number(inp.dataset.rid || 0);
        const val = (inp.value || "").trim();
        if (rid && val && ids.includes(rid)) amountOverrides[String(rid)] = val;
      });
      try {
        const res = await apiJson("/api/expenses/recurring/backfill", {
          method: "POST",
          body: JSON.stringify({
            date_from: df,
            date_to: dtEnd,
            recurring_ids: ids,
            amount_overrides: Object.keys(amountOverrides).length ? amountOverrides : undefined,
            respect_start_date: !!$("#rec-bf-respect-start")?.checked,
            include_inactive: !!$("#rec-bf-include-inactive")?.checked,
            dry_run: !!dryRun,
          }),
        });
        const rowsHtml = (res.per_rule || [])
          .map((x) => {
            const datesTxt = (x.dates || []).length ? ` (${x.dates.slice(0, 4).map(fmtDateOnly).join(", ")}${x.dates.length > 4 ? ` +${x.dates.length - 4}` : ""})` : "";
            const multiRateTxt = Array.isArray(x.amounts_used) && x.amounts_used.length > 1
              ? ` • stawki: ${fmtPln(x.amounts_used[0])}–${fmtPln(x.amounts_used[x.amounts_used.length - 1])}`
              : "";
            return `<div>• <strong>${esc(x.title)}</strong>: ${dryRun ? "do dodania" : "dodano"} <strong>${x.created}</strong> (${fmtPln(x.total_pln)}${multiRateTxt})${x.skipped_existing ? `, już zaksięgowane: ${x.skipped_existing}` : ""}${esc(datesTxt)}</div>`;
          })
          .join("");
        const head = dryRun
          ? `👁️ <strong>Podgląd (${esc(fmtDateOnly(res.date_from))} – ${esc(fmtDateOnly(res.date_to))})</strong>: do zaksięgowania <strong>${res.created_count}</strong> wpisów na łączną kwotę <strong>${fmtPln(res.total_amount_pln)}</strong> (pominięte istniejące: ${res.skipped_existing_count}).`
          : `✅ <strong>Zaksięgowano ${res.created_count} stałych opłat wstecz</strong> na łączną kwotę <strong>${fmtPln(res.total_amount_pln)}</strong> (pominięte duplikaty: ${res.skipped_existing_count}).`;
        if (box) {
          box.innerHTML = `<div class="alert ${dryRun ? "alert-info" : "alert-ok"}">${head}<div class="mt-4" style="font-size:11.5px;max-height:140px;overflow-y:auto">${rowsHtml}</div></div>`;
        }
        if (!dryRun) {
          showToast(`✅ Zaksięgowano ${res.created_count} stałych opłat wstecz (${fmtPln(res.total_amount_pln)})`);
          await loadExpensesTab();
        }
      } catch (err) {
        if (box) box.innerHTML = `<div class="alert alert-err">❌ ${esc(err.message)}</div>`;
      } finally {
        if (btnP) btnP.disabled = false;
        if (btnR) btnR.disabled = false;
      }
    }

    $("#btn-rec-backfill-open")?.addEventListener("click", () => openBackfillModal(null));
    $("#btn-rec-bf-close")?.addEventListener("click", closeBackfillModal);
    $("#btn-rec-bf-cancel")?.addEventListener("click", closeBackfillModal);
    $("#recurring-backfill-modal")?.addEventListener("click", (e) => {
      const pr = e.target.closest?.("[data-rec-bf-preset]");
      if (pr) applyRecBackfillPreset(pr.getAttribute("data-rec-bf-preset"));
    });
    $("#btn-rec-bf-sel-all")?.addEventListener("click", () => {
      document.querySelectorAll("#rec-bf-rules-list .rec-bf-chk").forEach((c) => { c.checked = true; });
    });
    $("#btn-rec-bf-sel-none")?.addEventListener("click", () => {
      document.querySelectorAll("#rec-bf-rules-list .rec-bf-chk").forEach((c) => { c.checked = false; });
    });
    $("#rec-bf-include-inactive")?.addEventListener("change", () => renderRecBackfillChecklist(null));
    $("#btn-rec-bf-preview")?.addEventListener("click", () => runRecBackfill(true));
    $("#btn-rec-bf-run")?.addEventListener("click", () => runRecBackfill(false));

    $("#btn-rec-materialize")?.addEventListener("click", async () => {
      try {
        const r = await apiJson("/api/expenses/recurring/materialize", { method: "POST", body: "{}" });
        showToast(`⚡ Naliczono należnych wydatków powtarzalnych: ${r.generated_count ?? 0}`);
        await loadExpensesTab();
      } catch (err) {
        showToast(err.message, true);
      }
    });

    $("#btn-exp-sync-signal")?.addEventListener("click", async () => {
      try {
        const month = $("#exp-month-picker")?.value || currentMonthIso();
        const r = await apiJson("/api/expenses/sync-signal", { method: "POST", body: JSON.stringify({ month }) });
        if (!r.ok) throw new Error(r.error || "Błąd synchronizacji Signal");
        const ed = r.result?.edited ? "zaktualizowano poprzednią wiadomość w miejscu" : "wysłano nowe podsumowanie";
        showToast(`📲 Wydatki na Signal: ${ed}`);
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Delegated row actions across Shopping & Expenses
    document.addEventListener("click", async (e) => {
      const t = e.target;
      if (!t || !t.closest) return;

      const sTog = t.closest("[data-shop-toggle]");
      if (sTog) {
        try {
          await apiJson("/api/shopping/update", {
            method: "POST",
            body: JSON.stringify({ item_id: Number(sTog.dataset.shopToggle), status: sTog.dataset.nextStatus }),
          });
          await loadShoppingTab();
        } catch (err) {
          showToast(err.message, true);
        }
        return;
      }

      const sPrio = t.closest("[data-shop-prio]");
      if (sPrio) {
        try {
          await apiJson("/api/shopping/update", {
            method: "POST",
            body: JSON.stringify({ item_id: Number(sPrio.dataset.shopPrio), priority: sPrio.dataset.nextPrio }),
          });
          await loadShoppingTab();
        } catch (err) {
          showToast(err.message, true);
        }
        return;
      }

      const sEdit = t.closest("[data-shop-edit]");
      if (sEdit) {
        const iid = Number(sEdit.dataset.shopEdit);
        const cur = (shoppingCache?.items || []).find((x) => x.item_id === iid);
        if (!cur) return;
        const nName = window.prompt("Nazwa produktu:", cur.name);
        if (nName === null) return;
        const nQty = window.prompt("Ilość (opcjonalnie):", cur.quantity || "");
        if (nQty === null) return;
        const nStore = window.prompt("Sklep (opcjonalnie):", cur.store || "");
        if (nStore === null) return;
        try {
          await apiJson("/api/shopping/update", {
            method: "POST",
            body: JSON.stringify({ item_id: iid, name: nName, quantity: nQty, store: nStore }),
          });
          showToast("Zapisano zmiany");
          await loadShoppingTab();
        } catch (err) {
          showToast(err.message, true);
        }
        return;
      }

      const sToExp = t.closest("[data-shop-to-exp]");
      if (sToExp) {
        const iid = Number(sToExp.dataset.shopToExp);
        const cur = (shoppingCache?.items || []).find((x) => x.item_id === iid);
        const amt = window.prompt(`Kwota wydatku (PLN) dla „${cur?.name || "zakupy"}”:`, cur?.estimated_price || "");
        if (!amt) return;
        try {
          await apiJson("/api/shopping/to-expense", {
            method: "POST",
            body: JSON.stringify({ item_ids: [iid], amount: amt, store: cur?.store || "", scope: cur?.scope || "HOUSEHOLD" }),
          });
          showToast("💸 Odhaczono i zapisano w Wydatkach");
          await loadShoppingTab();
        } catch (err) {
          showToast(err.message, true);
        }
        return;
      }

      const sDel = t.closest("[data-shop-del]");
      if (sDel) {
        try {
          await apiJson("/api/shopping/bulk", {
            method: "POST",
            body: JSON.stringify({ item_ids: [Number(sDel.dataset.shopDel)], action: "delete" }),
          });
          await loadShoppingTab();
        } catch (err) {
          showToast(err.message, true);
        }
        return;
      }

      const gotoAdd = t.closest("[data-goto-exp-add]");
      if (gotoAdd) {
        const mode = gotoAdd.dataset.gotoExpAdd || "purchases";
        if (typeof window.switchTab === "function") window.switchTab("expenses", "add");
        setAddExpenseMode(mode, { syncDropzone: true });
        return;
      }

      const scanRoute = t.closest("[data-scan-route]");
      if (scanRoute && lastScanSuggested) {
        applyScanSuggestionToForm(lastScanSuggested, scanRoute.dataset.scanRoute);
        showToast(`🔀 Przełączono formularz na: ${scanRoute.textContent.trim()}`);
        return;
      }

      const vAddCost = t.closest("[data-veh-add-cost]");
      if (vAddCost) {
        const vid = vAddCost.dataset.vehAddCost;
        if (typeof window.switchTab === "function") window.switchTab("expenses", "add");
        setAddExpenseMode("vehicles", { vehicleId: vid, syncDropzone: true });
        return;
      }

      const vFilterBtn = t.closest("[data-veh-filter-btn]");
      if (vFilterBtn) {
        const vid = vFilterBtn.dataset.vehFilterBtn;
        const sel = $("#veh-filter-vehicle");
        if (sel) {
          sel.value = vid;
          if (window.AlfredListKit?.syncMultiFilter) window.AlfredListKit.syncMultiFilter(sel);
        }
        await loadVehiclesPanel();
        $("#expenses-vehicles-tbody")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
        return;
      }

      const vEdit = t.closest("[data-veh-edit]");
      if (vEdit) {
        openVehicleEditModal(Number(vEdit.dataset.vehEdit));
        return;
      }

      const vDel = t.closest("[data-veh-del]");
      if (vDel) {
        if (!window.confirm("Usunąć ten pojazd z garażu? Dotychczasowe wydatki pozostaną w historii (bez przypisanego pojazdu).")) return;
        try {
          await apiJson("/api/expenses/vehicles/delete", {
            method: "POST",
            body: JSON.stringify({ vehicle_id: Number(vDel.dataset.vehDel) }),
          });
          showToast("🗑️ Usunięto pojazd z garażu");
          await loadVehiclesPanel();
        } catch (err) {
          showToast(err.message, true);
        }
        return;
      }

      const closePrev = t.closest("[data-close-preview-box]");
      if (closePrev) {
        const b = $(closePrev.dataset.closePreviewBox);
        if (b) b.innerHTML = "";
        return;
      }

      const eRec = t.closest("[data-exp-receipt-id]");
      if (eRec) {
        showReceiptPreview(Number(eRec.dataset.expReceiptId), eRec.dataset.previewBox || "#exp-receipt-preview");
        return;
      }
      if (t.id === "btn-exp-receipt-close") {
        const box = $("#exp-receipt-preview");
        if (box) box.innerHTML = "";
        return;
      }

      const eEdit = t.closest("[data-exp-edit]");
      if (eEdit) {
        openExpenseEditModal(Number(eEdit.dataset.expEdit));
        return;
      }

      const eDup = t.closest("[data-exp-dup]");
      if (eDup) {
        const eid = Number(eDup.dataset.expDup);
        const cur = findExpenseById(eid);
        if (!cur) return;
        try {
          await apiJson("/api/expenses/add", {
            method: "POST",
            body: JSON.stringify({
              title: cur.title,
              amount: cur.amount,
              currency: cur.currency,
              category: cur.category,
              merchant: cur.merchant,
              paid_by: cur.paid_by,
              payer_splits: Array.isArray(cur.payer_splits) && cur.payer_splits.length >= 2 ? cur.payer_splits : [],
              beneficiary: cur.beneficiary,
              expense_date: todayIso(),
              scope: cur.scope,
              source: "manual",
              expense_section: cur.expense_section || "purchases",
              document_type: cur.document_type || "manual",
              vehicle_id: cur.vehicle_id || null,
              vehicle_expense_type: cur.vehicle_expense_type || "",
              notes: cur.notes,
            }),
          });
          showToast(`📋 Zduplikowano wydatek „${cur.title}” na dzisiaj`);
          await loadExpensesTab();
        } catch (err) {
          showToast(err.message, true);
        }
        return;
      }

      const eDel = t.closest("[data-exp-del]");
      if (eDel) {
        if (!window.confirm("Usunąć ten wydatek?")) return;
        try {
          await apiJson("/api/expenses/bulk", {
            method: "POST",
            body: JSON.stringify({ expense_ids: [Number(eDel.dataset.expDel)], action: "delete" }),
          });
          await loadExpensesTab();
        } catch (err) {
          showToast(err.message, true);
        }
        return;
      }

      const rEdit = t.closest("[data-rec-edit]");
      if (rEdit) {
        openRecurringEditModal(Number(rEdit.dataset.recEdit));
        return;
      }

      const rLog = t.closest("[data-rec-log-now]");
      if (rLog) {
        openRecurringLogModal(Number(rLog.dataset.recLogNow));
        return;
      }

      const rBf = t.closest("[data-rec-backfill]");
      if (rBf) {
        openBackfillModal(Number(rBf.dataset.recBackfill));
        return;
      }

      const rTog = t.closest("[data-rec-toggle]");
      if (rTog) {
        try {
          await apiJson("/api/expenses/recurring/update", {
            method: "POST",
            body: JSON.stringify({ recurring_id: Number(rTog.dataset.recToggle), active: rTog.dataset.nextActive === "1" }),
          });
          await loadExpensesTab();
        } catch (err) {
          showToast(err.message, true);
        }
        return;
      }

      const rDel = t.closest("[data-rec-del]");
      if (rDel) {
        if (!window.confirm("Usunąć tę regułę wydatku powtarzalnego?")) return;
        try {
          await apiJson("/api/expenses/recurring/bulk", {
            method: "POST",
            body: JSON.stringify({ recurring_ids: [Number(rDel.dataset.recDel)], action: "delete" }),
          });
          await loadExpensesTab();
        } catch (err) {
          showToast(err.message, true);
        }
        return;
      }

      // 1-click manual booking for a pending unpaid utility forecast (idempotent with future portal sync)
      const bookPending = t.closest("[data-book-pending-fc]");
      if (bookPending) {
        const extKey = String(bookPending.dataset.bookPendingFc || "").trim();
        const accId = Number(bookPending.dataset.bookPendingAcc || 0);
        const docNum = String(bookPending.dataset.bookPendingDoc || "").trim();
        if (!accId || (!extKey && !docNum)) return;
        bookPending.disabled = true;
        try {
          const r = await apiJson("/api/expenses/utilities/book-forecast", {
            method: "POST",
            body: JSON.stringify({ account_id: accId, external_key: extKey, document_number: docNum }),
          });
          showToast(r.prepaid_in_advance ? "⚡ Zaksięgowano prognozę (opłacona do przodu)" : "✅ Zaksięgowano prognozę jako opłaconą");
          await Promise.all([loadExpensesTab(), loadUtilitiesPanel(), loadEReceiptsPanel()]);
        } catch (err) {
          showToast(err.message || "Nie udało się zaksięgować prognozy", true);
        } finally {
          bookPending.disabled = false;
        }
        return;
      }

      // E-Paragony account card actions
      const erSync = t.closest("[data-er-sync]");
      if (erSync) {
        const aid = Number(erSync.dataset.erSync);
        const selDaysEl = $("#er-sync-days");
        const syncDays = selDaysEl ? Number(selDaysEl.value) : 90;
        const rangeLbl = selDaysEl?.selectedOptions?.[0]?.textContent?.trim() || `${syncDays} dni`;
        const box = $("#ereceipts-sync-banner");
        erSync.disabled = true;
        if (box) box.innerHTML = `<div class="muted-note">⏳ Synchronizuję konto #${aid} (${esc(rangeLbl)})… Możesz śledzić postęp lub zatrzymać zadanie w zasobniku ⚙️ w górnym pasku.</div>`;
        try {
          const r = await apiJson("/api/expenses/ereceipts/sync", {
            method: "POST",
            body: JSON.stringify({ account_id: aid, days: syncDays }),
          });
          if (r.skipped) {
            showToast(`⏳ ${r.error || "Synchronizacja już trwa"}`, true);
            if (box) box.innerHTML = `<div class="alert alert-warn">⏳ ${esc(r.error || "Synchronizacja już trwa")}</div>`;
          } else {
            const spanNote = r.oldest_new_date ? ` • nowe od ${esc(r.oldest_new_date)}` : "";
            const preNote = r.auto_booked_prepaid_count ? ` • ⚡ auto-zaksięgowano opłaconych do przodu prognoz: <strong>${r.auto_booked_prepaid_count}</strong>` : "";
            const pendNote = r.pending_forecasts_count ? ` • ⏳ oczekujących prognoz: <strong>${r.pending_forecasts_count}</strong>` : "";
            showToast(`✅ Zsynchronizowano: nowych ${r.saved_new || 0}${r.auto_booked_prepaid_count ? ` (⚡ ${r.auto_booked_prepaid_count} do przodu)` : ""}, duplikatów ${r.skipped_duplicate || 0}`);
            if (box) box.innerHTML = `<div class="alert alert-ok">✅ <strong>${esc(r.label || "Konto")}</strong> (${esc(rangeLbl)}): nowych dokumentów <strong>${r.saved_new || 0}</strong>, pominiętych duplikatów: <strong>${r.skipped_duplicate || 0}</strong>${preNote}${pendNote}${spanNote}.</div>`;
          }
          await Promise.all([loadEReceiptsPanel(), loadExpensesTab()]);
        } catch (err) {
          showToast(err.message, true);
          if (box) box.innerHTML = `<div class="alert alert-err">❌ ${esc(err.message)}</div>`;
          await loadEReceiptsPanel();
        } finally {
          erSync.disabled = false;
        }
        return;
      }

      const erKeepalive = t.closest("[data-er-keepalive]");
      if (erKeepalive) {
        const aid = Number(erKeepalive.dataset.erKeepalive);
        const box = $("#ereceipts-sync-banner");
        erKeepalive.disabled = true;
        if (box) box.innerHTML = `<div class="muted-note">💓 Wysyłam lekki ping podtrzymujący sesję konta #${aid}…</div>`;
        try {
          const r = await apiJson("/api/expenses/ereceipts/keepalive", {
            method: "POST",
            body: JSON.stringify({ account_id: aid }),
          });
          if (r.skipped) {
            showToast(`⏳ ${r.error || "Operacja już trwa"}`, true);
            if (box) box.innerHTML = `<div class="alert alert-warn">⏳ ${esc(r.error || "Operacja już trwa")}</div>`;
          } else if (r.ok) {
            const expBit = r.session_expires_hint ? ` • okno SSO/tokenu do ~${esc(fmtTime(r.session_expires_hint))}` : "";
            const streakBit = r.keepalive_ok_streak ? ` • seria pingów: <strong>${r.keepalive_ok_streak}×</strong>` : "";
            showToast(`💓 Sesja aktywna: ${r.label || `#${aid}`}`);
            if (box) box.innerHTML = `<div class="alert alert-ok">💓 <strong>${esc(r.label || `#${aid}`)}</strong>: sesja podtrzymana i odświeżona${streakBit}${expBit}.</div>`;
          } else if (r.expired) {
            showToast(`🔐 Sesja ${r.label || `#${aid}`} wygasła — kliknij „Edytuj / Odnów”`, true);
            if (box) box.innerHTML = `<div class="alert alert-warn">🔐 <strong>${esc(r.label || `#${aid}`)}</strong>: sesja wygasła (${esc(r.error || "wymagane ponowne logowanie")}). Kliknij <strong>✏️ Edytuj / Odnów</strong> i zaloguj się ponownie.</div>`;
          } else {
            showToast(`⚠️ Chwilowy błąd sieci (sesja nie została oznaczona jako wygasła): ${r.error || ""}`, true);
            if (box) box.innerHTML = `<div class="alert alert-warn">⚠️ <strong>${esc(r.label || `#${aid}`)}</strong>: chwilowy błąd keep-alive (${esc(r.error || "brak odpowiedzi")}) — kolejna próba za chwilę.</div>`;
          }
          await loadEReceiptsPanel();
        } catch (err) {
          showToast(err.message, true);
          if (box) box.innerHTML = `<div class="alert alert-err">❌ ${esc(err.message)}</div>`;
        } finally {
          erKeepalive.disabled = false;
        }
        return;
      }

      const erEdit = t.closest("[data-er-edit]");
      if (erEdit) {
        populateEReceiptFormForEdit(Number(erEdit.dataset.erEdit));
        return;
      }

      const erDel = t.closest("[data-er-del]");
      if (erDel) {
        if (!window.confirm("Usunąć to konto e-paragonów? Dotychczas pobrane wydatki zostaną zachowane.")) return;
        try {
          await apiJson("/api/expenses/ereceipts/accounts/delete", {
            method: "POST",
            body: JSON.stringify({ account_id: Number(erDel.dataset.erDel) }),
          });
          showToast("🗑️ Usunięto konto e-paragonów");
          await loadEReceiptsPanel();
        } catch (err) {
          showToast(err.message, true);
        }
      }
    });

    // E-Paragony UI form bindings
    $("#er-auth-mode")?.addEventListener("change", () => syncEReceiptModeVisibility());
    $("#er-provider")?.addEventListener("change", () => {
      const prov = $("#er-provider")?.value || "lidl";
      const isNew = !$("#er-acc-id")?.value;
      if (isNew) {
        if (prov === "myorlen" || prov === "tauron") {
          if ($("#er-beneficiary")) $("#er-beneficiary").value = "dom";
          if ($("#er-interval")) $("#er-interval").value = "360";
          if ($("#er-auto-shop")) $("#er-auto-shop").checked = false;
        } else {
          if ($("#er-beneficiary") && $("#er-beneficiary").value === "dom") $("#er-beneficiary").value = "wspolne";
          if ($("#er-interval") && $("#er-interval").value === "360") $("#er-interval").value = "60";
        }
      }
      syncEReceiptModeVisibility({ forceDefaultMode: isNew });
    });
    $("#btn-ereceipts-refresh")?.addEventListener("click", () => loadEReceiptsPanel());
    $("#btn-er-form-reset")?.addEventListener("click", () => resetEReceiptForm({ returnToList: true }));

    if (window.AlfredListKit?.wireExplicitSearchBar) {
      window.AlfredListKit.wireExplicitSearchBar({
        controls: ["#er-filter-q", "#er-filter-provider", "#er-filter-status"],
        button: "#btn-er-filter-search",
        target: "#ereceipts-accounts-list",
        label: "⏳ Filtrowanie kont…",
        onSearch: renderFilteredEReceiptAccounts,
      });
    } else {
      $("#btn-er-filter-search")?.addEventListener("click", renderFilteredEReceiptAccounts);
    }

    $("#er-backfill-toolbar")?.addEventListener("click", async (e) => {
      const bulkBtn = e.target.closest?.("[data-er-bulk-act]");
      if (bulkBtn) {
        const act = bulkBtn.getAttribute("data-er-bulk-act");
        const selIds = Array.from(eReceiptSelectedIds).filter((id) =>
          (eReceiptAccountsCache || []).some((a) => Number(a.account_id) === id)
        );
        if (!selIds.length) {
          showToast("Zaznacz przynajmniej jedno konto e-paragonów", true);
          return;
        }
        if (act === "delete" && !window.confirm(`Usunąć ${selIds.length} zaznaczonych kont e-paragonów? Dotychczas pobrane wydatki zostaną zachowane.`)) {
          return;
        }
        bulkBtn.disabled = true;
        try {
          const r = await apiJson("/api/expenses/ereceipts/accounts/bulk", {
            method: "POST",
            body: JSON.stringify({ action: act, account_ids: selIds }),
          });
          const lblMap = { enable: "▶️ Włączono auto-sync", disable: "⏸️ Wyłączono auto-sync", delete: "🗑️ Usunięto konta" };
          showToast(`${lblMap[act] || "Zaktualizowano"}: ${r.changed ?? selIds.length}`);
          if (act === "delete") selIds.forEach((id) => eReceiptSelectedIds.delete(id));
          await loadEReceiptsPanel();
        } catch (err) {
          showToast(err.message || "Błąd akcji masowej kont", true);
        } finally {
          bulkBtn.disabled = false;
        }
        return;
      }
      const btn = e.target.closest?.("[data-er-sel-preset]");
      if (!btn) return;
      const preset = btn.getAttribute("data-er-sel-preset");
      eReceiptSelectedIds.clear();
      const targetList = preset === "all" ? getFilteredEReceiptAccounts() : (eReceiptAccountsCache || []);
      for (const a of targetList) {
        const aid = Number(a.account_id);
        if (preset === "all") eReceiptSelectedIds.add(aid);
        else if (preset === "lidl" && a.provider === "lidl") eReceiptSelectedIds.add(aid);
        else if (preset === "biedronka" && a.provider === "biedronka") eReceiptSelectedIds.add(aid);
        else if (preset === "rossmann" && a.provider === "rossmann") eReceiptSelectedIds.add(aid);
        else if (preset === "myorlen" && a.provider === "myorlen") eReceiptSelectedIds.add(aid);
        else if (preset === "tauron" && a.provider === "tauron") eReceiptSelectedIds.add(aid);
      }
      syncEReceiptSelectionUi();
    });

    $("#ereceipts-accounts-list")?.addEventListener("change", (e) => {
      const chk = e.target.closest?.(".er-acc-chk");
      if (!chk) return;
      const aid = Number(chk.value);
      if (chk.checked) eReceiptSelectedIds.add(aid);
      else eReceiptSelectedIds.delete(aid);
      syncEReceiptSelectionUi();
    });

    $("#btn-ereceipts-sync-all")?.addEventListener("click", async () => {
      const btn = $("#btn-ereceipts-sync-all");
      const box = $("#ereceipts-sync-banner");
      const selIds = Array.from(eReceiptSelectedIds).filter((id) =>
        (eReceiptAccountsCache || []).some((a) => Number(a.account_id) === id)
      );
      if (!selIds.length) {
        showToast("Zaznacz przynajmniej jedno sparowane konto do backfillu", true);
        return;
      }
      const selDaysEl = $("#er-sync-days");
      const syncDays = selDaysEl ? Number(selDaysEl.value) : 90;
      const rangeLbl = selDaysEl?.selectedOptions?.[0]?.textContent?.trim() || `${syncDays} dni`;
      const selNames = (eReceiptAccountsCache || [])
        .filter((a) => selIds.includes(Number(a.account_id)))
        .map((a) => a.label)
        .join(", ");
      if (btn) btn.disabled = true;
      if (box) {
        box.innerHTML = `<div class="muted-note">⏳ Uruchamiam backfill (${esc(rangeLbl)}) dla <strong>${selIds.length}</strong> zaznaczonych kont: ${esc(selNames)}… Postęp i anulowanie w zasobniku ⚙️.</div>`;
      }
      try {
        const r = await apiJson("/api/expenses/ereceipts/sync", {
          method: "POST",
          body: JSON.stringify({ force: true, days: syncDays, account_ids: selIds }),
        });
        if (r.skipped) {
          if (box) box.innerHTML = `<div class="alert alert-warn">⏳ ${esc(r.message || "Synchronizacja już trwa.")}</div>`;
        } else {
          const perAccHtml = Array.isArray(r.results) && r.results.length
            ? `<div class="mt-4" style="font-size:12px">${r.results.map((x) => {
                if (x.ok === false) return `<div>❌ <strong>${esc(x.label || `#${x.account_id}`)}</strong>: ${esc(x.error || "błąd")}</div>`;
                const span = x.oldest_new_date ? ` (nowe od ${esc(x.oldest_new_date)})` : "";
                const preB = x.auto_booked_prepaid_count ? ` • ⚡ prognozy do przodu: <strong>${x.auto_booked_prepaid_count}</strong>` : "";
                const pendB = x.pending_forecasts_count ? ` • ⏳ oczekujących prognoz: ${x.pending_forecasts_count}` : "";
                return `<div>✅ <strong>${esc(x.label || `#${x.account_id}`)}</strong>: nowych <strong>${x.saved_new || 0}</strong>, duplikatów ${x.skipped_duplicate || 0}${preB}${pendB}${span}</div>`;
              }).join("")}</div>`
            : "";
          const preSummary = r.auto_booked_prepaid_count ? ` • ⚡ auto-zaksięgowano opłaconych do przodu prognoz: <strong>${r.auto_booked_prepaid_count}</strong>` : "";
          if (box) {
            box.innerHTML = `<div class="alert alert-ok">✅ Backfill zakończony (${esc(rangeLbl)}) — kont: <strong>${r.synced_accounts || 0}</strong> • nowych dokumentów: <strong>${r.saved_new || 0}</strong> • duplikatów: <strong>${r.skipped_duplicate || 0}</strong>${preSummary}.${perAccHtml}</div>`;
          }
          showToast(`✅ Pobrano ${r.saved_new || 0} nowych dokumentów${r.auto_booked_prepaid_count ? ` (⚡ ${r.auto_booked_prepaid_count} do przodu)` : ""} (${r.synced_accounts || 0} kont)`);
        }
        await Promise.all([loadEReceiptsPanel(), loadExpensesTab()]);
      } catch (err) {
        if (box) box.innerHTML = `<div class="alert alert-err">❌ ${esc(err.message)}</div>`;
      } finally {
        syncEReceiptSelectionUi();
      }
    });

    $("#btn-er-oauth-init")?.addEventListener("click", async () => {
      const st = $("#er-form-status");
      try {
        const r = await apiJson("/api/expenses/ereceipts/oauth/init", {
          method: "POST",
          body: JSON.stringify({
            account_id: $("#er-acc-id")?.value ? Number($("#er-acc-id").value) : null,
            provider: $("#er-provider")?.value || "lidl",
            label: ($("#er-label")?.value || "").trim(),
            owner_id: $("#er-owner")?.value || "przemek",
            default_scope: $("#er-scope")?.value || "HOUSEHOLD",
            default_beneficiary: $("#er-beneficiary")?.value || "wspolne",
            auto_sync_interval_minutes: Number($("#er-interval")?.value || 60),
            auto_mark_shopping: !!$("#er-auto-shop")?.checked,
          }),
        });
        if ($("#er-oauth-state")) $("#er-oauth-state").value = r.state || "";
        const lnk = $("#er-oauth-link");
        const cpBtn = $("#btn-er-oauth-copy");
        if (lnk && r.auth_url) {
          lnk.href = r.auth_url;
          lnk.classList.remove("hidden");
        }
        if (cpBtn && r.auth_url) {
          cpBtn.dataset.copyUrl = r.auth_url;
          cpBtn.classList.remove("hidden");
        }
        if (st) {
          st.innerHTML = `<div class="alert alert-info">🔗 Wygenerowano link PKCE. <strong>W Safari (macOS):</strong> kliknij <em>„📋 Kopiuj link logowania”</em>, otwórz w Chrome (Konsola <code>⌥⌘J</code>) lub w nowej karcie Safari z otwartym <code>⌥⌘I → Sieć</code> — błąd <em>„Safari cannot open the page…”</em> po zalogowaniu jest normalny, a kod <code>${esc(r.redirect_uri)}?code=…</code> znajdziesz w nagłówku <code>Location</code> (302) lub w Konsoli Chrome.</div>`;
        }
      } catch (err) {
        if (st) st.innerHTML = `<div class="alert alert-err">❌ ${esc(err.message)}</div>`;
      }
    });

    $("#btn-er-oauth-copy")?.addEventListener("click", async () => {
      const url = $("#btn-er-oauth-copy")?.dataset.copyUrl || $("#er-oauth-link")?.href || "";
      if (!url) return;
      try {
        await navigator.clipboard.writeText(url);
        showToast("📋 Skopiowano link logowania OAuth2 PKCE");
      } catch {
        const ta = document.createElement("textarea");
        ta.value = url;
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        document.body.removeChild(ta);
        showToast("📋 Skopiowano link logowania OAuth2 PKCE");
      }
    });

    $("#btn-er-oauth-complete")?.addEventListener("click", async () => {
      const st = $("#er-form-status");
      const btn = $("#btn-er-oauth-complete");
      if (btn) btn.disabled = true;
      try {
        const r = await apiJson("/api/expenses/ereceipts/oauth/complete", {
          method: "POST",
          body: JSON.stringify({
            state: ($("#er-oauth-state")?.value || "").trim(),
            callback_url: ($("#er-oauth-code")?.value || "").trim(),
            account_id: $("#er-acc-id")?.value ? Number($("#er-acc-id").value) : null,
            label: ($("#er-label")?.value || "").trim(),
            owner_id: $("#er-owner")?.value || "przemek",
            default_scope: $("#er-scope")?.value || "HOUSEHOLD",
            default_beneficiary: $("#er-beneficiary")?.value || "wspolne",
            auto_sync_interval_minutes: Number($("#er-interval")?.value || 60),
            auto_mark_shopping: !!$("#er-auto-shop")?.checked,
            sync_now: true,
          }),
        });
        const syncNote = r.sync?.ok
          ? ` Pobrano ${r.sync.saved_new || 0} nowych e-paragonów.`
          : (r.sync?.error ? ` Uwaga przy pierwszym syncu: ${r.sync.error}` : "");
        const okHtml = `<div class="alert alert-ok">✅ Połączono konto <strong>${esc(r.account?.label || "")}</strong>!${esc(syncNote)}</div>`;
        if (st) st.innerHTML = okHtml;
        if ($("#ereceipts-sync-banner")) $("#ereceipts-sync-banner").innerHTML = okHtml;
        showToast("✅ Konto połączone!");
        resetEReceiptForm({ returnToList: true });
        await Promise.all([loadEReceiptsPanel(), loadExpensesTab()]);
      } catch (err) {
        if (st) st.innerHTML = `<div class="alert alert-err">❌ ${esc(err.message)}</div>`;
      } finally {
        if (btn) btn.disabled = false;
      }
    });

    $("#btn-er-rossmann-login")?.addEventListener("click", async () => {
      const st = $("#er-form-status");
      const btn = $("#btn-er-rossmann-login");
      const username = ($("#er-rossmann-user")?.value || "").trim();
      const password = $("#er-rossmann-pass")?.value || "";
      if (!username || !password) {
        if (st) st.innerHTML = '<div class="alert alert-err">❌ Podaj login (e-mail) oraz hasło do konta Rossmann PL.</div>';
        return;
      }
      if (btn) btn.disabled = true;
      if (st) st.innerHTML = '<div class="muted-note">⏳ Loguję do Rossmann PL i pobieram początkową historię zakupów…</div>';
      try {
        const r = await apiJson("/api/expenses/ereceipts/rossmann/login", {
          method: "POST",
          body: JSON.stringify({
            account_id: $("#er-acc-id")?.value ? Number($("#er-acc-id").value) : null,
            username,
            password,
            api_base_url: ($("#er-rossmann-base")?.value || "").trim(),
            label: ($("#er-label")?.value || "").trim(),
            owner_id: $("#er-owner")?.value || "przemek",
            default_scope: $("#er-scope")?.value || "HOUSEHOLD",
            default_beneficiary: $("#er-beneficiary")?.value || "wspolne",
            auto_sync_interval_minutes: Number($("#er-interval")?.value || 60),
            enabled: !!$("#er-enabled")?.checked,
            auto_mark_shopping: !!$("#er-auto-shop")?.checked,
            sync_now: true,
          }),
        });
        const syncNote = r.sync?.ok
          ? ` Pobrano ${r.sync.saved_new || 0} nowych zakupów (duplikatów: ${r.sync.skipped_duplicate || 0}).`
          : (r.sync?.error ? ` Uwaga przy pierwszym syncu: ${r.sync.error}` : "");
        const okHtml = `<div class="alert alert-ok">✅ Połączono konto Rossmann PL <strong>${esc(r.account?.label || "")}</strong> (zapisano wyłącznie odświeżany JWT)!${esc(syncNote)}</div>`;
        if (st) st.innerHTML = okHtml;
        if ($("#ereceipts-sync-banner")) $("#ereceipts-sync-banner").innerHTML = okHtml;
        showToast("💄 Konto Rossmann PL połączone!");
        resetEReceiptForm({ returnToList: true });
        await Promise.all([loadEReceiptsPanel(), loadExpensesTab()]);
      } catch (err) {
        if (st) st.innerHTML = `<div class="alert alert-err">❌ ${esc(err.message)}</div>`;
      } finally {
        if (btn) btn.disabled = false;
      }
    });

    async function submitMyOrlenLogin({ isMfa = false } = {}) {
      const st = $("#er-form-status");
      const btn = isMfa ? $("#btn-er-myorlen-mfa-confirm") : $("#btn-er-myorlen-login");
      const payload = {
        account_id: $("#er-acc-id")?.value ? Number($("#er-acc-id").value) : null,
        label: ($("#er-label")?.value || "").trim(),
        owner_id: $("#er-owner")?.value || "przemek",
        default_scope: $("#er-scope")?.value || "HOUSEHOLD",
        default_beneficiary: $("#er-beneficiary")?.value || "dom",
        auto_sync_interval_minutes: Number($("#er-interval")?.value || 360),
        enabled: !!$("#er-enabled")?.checked,
        linked_recurring_id: $("#er-myorlen-linked-rec")?.value ? Number($("#er-myorlen-linked-rec").value) : null,
        agreement_number: ($("#er-myorlen-agreement")?.value || "").trim(),
        include_forecasts: !!$("#er-myorlen-forecasts")?.checked,
        auto_book_prepaid_forecasts: $("#er-myorlen-auto-prepaid") ? !!$("#er-myorlen-auto-prepaid").checked : true,
        session_keepalive_enabled: $("#er-myorlen-keepalive") ? !!$("#er-myorlen-keepalive").checked : true,
        keepalive_interval_minutes: Math.max(5, Math.min(60, Number($("#er-myorlen-keepalive-min")?.value || 10))),
        api_base_url: ($("#er-myorlen-base")?.value || "").trim(),
        sync_now: true,
      };
      if (isMfa) {
        payload.mfa_state_id = ($("#er-myorlen-mfa-state")?.value || "").trim();
        payload.mfa_code = ($("#er-myorlen-mfa-code")?.value || "").trim();
        if (!payload.mfa_code) {
          if (st) st.innerHTML = '<div class="alert alert-err">❌ Wpisz kod weryfikacyjny SMS/OTP z OrlenID.</div>';
          return;
        }
      } else {
        payload.username = ($("#er-myorlen-user")?.value || "").trim();
        payload.password = $("#er-myorlen-pass")?.value || "";
        payload.login_mode = $("#er-myorlen-login-mode")?.value || "auto";
        if (!payload.username || !payload.password) {
          if (st) st.innerHTML = '<div class="alert alert-err">❌ Podaj login (e-mail / nr klienta) oraz hasło do eBOK myORLEN.</div>';
          return;
        }
      }
      if (btn) btn.disabled = true;
      if (st) st.innerHTML = `<div class="muted-note">⏳ ${isMfa ? "Weryfikuję kod SMS OrlenID i synchronizuję faktury…" : "Loguję do eBOK myORLEN i pobieram faktury za gaz…"}</div>`;
      try {
        const r = await apiJson("/api/expenses/ereceipts/myorlen/login", {
          method: "POST",
          body: JSON.stringify(payload),
        });
        if (r.mfa_required) {
          if ($("#er-myorlen-mfa-state")) $("#er-myorlen-mfa-state").value = r.mfa_state_id || "";
          if ($("#er-myorlen-mfa-msg")) $("#er-myorlen-mfa-msg").textContent = r.message || "Wpisz kod SMS wysłany przez OrlenID.";
          $("#er-myorlen-mfa-box")?.classList.remove("hidden");
          $("#er-myorlen-mfa-code")?.focus();
          if (st) st.innerHTML = `<div class="alert alert-warn">📲 ${esc(r.message || "Wymagany kod SMS z OrlenID")}</div>`;
          return;
        }
        $("#er-myorlen-mfa-box")?.classList.add("hidden");
        const lnkNote = r.sync?.linked_recurring_title ? ` Powiązano z opłatą „${r.sync.linked_recurring_title}”.` : "";
        const preNote = r.sync?.auto_booked_prepaid_count ? ` Auto-zaksięgowano opłaconych do przodu prognoz: ${r.sync.auto_booked_prepaid_count}.` : "";
        const syncNote = r.sync?.ok
          ? ` Pobrano ${r.sync.saved_new || 0} nowych faktur (duplikatów: ${r.sync.skipped_duplicate || 0}).${preNote}${lnkNote}`
          : (r.sync?.error ? ` Uwaga przy pierwszym syncu: ${r.sync.error}` : "");
        const okHtml = `<div class="alert alert-ok">✅ Połączono konto eBOK myORLEN <strong>${esc(r.account?.label || "")}</strong>!${esc(syncNote)}</div>`;
        if (st) st.innerHTML = okHtml;
        if ($("#ereceipts-sync-banner")) $("#ereceipts-sync-banner").innerHTML = okHtml;
        showToast("🔥 Konto eBOK myORLEN połączone!");
        resetEReceiptForm({ returnToList: true });
        await Promise.all([loadEReceiptsPanel(), loadExpensesTab()]);
      } catch (err) {
        if (st) st.innerHTML = `<div class="alert alert-err">❌ ${esc(err.message)}</div>`;
      } finally {
        if (btn) btn.disabled = false;
      }
    }

    $("#btn-er-myorlen-login")?.addEventListener("click", () => submitMyOrlenLogin({ isMfa: false }));
    $("#btn-er-myorlen-mfa-confirm")?.addEventListener("click", () => submitMyOrlenLogin({ isMfa: true }));

    async function submitTauronLogin({ isMfa = false } = {}) {
      const st = $("#er-form-status");
      const btn = isMfa ? $("#btn-er-tauron-mfa-confirm") : $("#btn-er-tauron-login");
      const payload = {
        account_id: $("#er-acc-id")?.value ? Number($("#er-acc-id").value) : null,
        label: ($("#er-label")?.value || "").trim(),
        owner_id: $("#er-owner")?.value || "przemek",
        default_scope: $("#er-scope")?.value || "HOUSEHOLD",
        default_beneficiary: $("#er-beneficiary")?.value || "dom",
        auto_sync_interval_minutes: Number($("#er-interval")?.value || 360),
        enabled: !!$("#er-enabled")?.checked,
        linked_recurring_id: $("#er-tauron-linked-rec")?.value ? Number($("#er-tauron-linked-rec").value) : null,
        ppe_number: ($("#er-tauron-ppe")?.value || "").trim(),
        client_number: ($("#er-tauron-client")?.value || "").trim(),
        include_forecasts: !!$("#er-tauron-forecasts")?.checked,
        auto_book_prepaid_forecasts: $("#er-tauron-auto-prepaid") ? !!$("#er-tauron-auto-prepaid").checked : true,
        session_keepalive_enabled: $("#er-tauron-keepalive") ? !!$("#er-tauron-keepalive").checked : true,
        keepalive_interval_minutes: Math.max(5, Math.min(60, Number($("#er-tauron-keepalive-min")?.value || 10))),
        api_base_url: ($("#er-tauron-base")?.value || "").trim(),
        sync_now: true,
      };
      if (isMfa) {
        payload.mfa_state_id = ($("#er-tauron-mfa-state")?.value || "").trim();
        payload.mfa_code = ($("#er-tauron-mfa-code")?.value || "").trim();
        if (!payload.mfa_code) {
          if (st) st.innerHTML = '<div class="alert alert-err">❌ Wpisz kod weryfikacyjny OTP/2FA z Mój TAURON.</div>';
          return;
        }
      } else {
        payload.username = ($("#er-tauron-user")?.value || "").trim();
        payload.password = $("#er-tauron-pass")?.value || "";
        if (!payload.username || !payload.password) {
          if (st) st.innerHTML = '<div class="alert alert-err">❌ Podaj adres e-mail (login) oraz hasło do konta Mój TAURON.</div>';
          return;
        }
      }
      if (btn) btn.disabled = true;
      if (st) st.innerHTML = `<div class="muted-note">⏳ ${isMfa ? "Weryfikuję kod 2FA Mój TAURON i synchronizuję faktury…" : "Loguję do Mój TAURON (Keycloak SSO) i pobieram faktury za prąd…"}</div>`;
      try {
        const r = await apiJson("/api/expenses/ereceipts/tauron/login", {
          method: "POST",
          body: JSON.stringify(payload),
        });
        if (r.mfa_required) {
          if ($("#er-tauron-mfa-state")) $("#er-tauron-mfa-state").value = r.mfa_state_id || "";
          if ($("#er-tauron-mfa-msg")) $("#er-tauron-mfa-msg").textContent = r.message || "Wpisz kod jednorazowy z Mój TAURON.";
          $("#er-tauron-mfa-box")?.classList.remove("hidden");
          $("#er-tauron-mfa-code")?.focus();
          if (st) st.innerHTML = `<div class="alert alert-warn">📲 ${esc(r.message || "Wymagany kod 2FA Mój TAURON")}</div>`;
          return;
        }
        $("#er-tauron-mfa-box")?.classList.add("hidden");
        const lnkNote = r.sync?.linked_recurring_title ? ` Powiązano z opłatą „${r.sync.linked_recurring_title}”.` : "";
        const preNote = r.sync?.auto_booked_prepaid_count ? ` Auto-zaksięgowano opłaconych do przodu prognoz: ${r.sync.auto_booked_prepaid_count}.` : "";
        const syncNote = r.sync?.ok
          ? ` Pobrano ${r.sync.saved_new || 0} nowych faktur (duplikatów: ${r.sync.skipped_duplicate || 0}).${preNote}${lnkNote}`
          : (r.sync?.error ? ` Uwaga przy pierwszym syncu: ${r.sync.error}` : "");
        const okHtml = `<div class="alert alert-ok">✅ Połączono konto Mój TAURON <strong>${esc(r.account?.label || "")}</strong>!${esc(syncNote)}</div>`;
        if (st) st.innerHTML = okHtml;
        if ($("#ereceipts-sync-banner")) $("#ereceipts-sync-banner").innerHTML = okHtml;
        showToast("⚡ Konto Mój TAURON połączone!");
        resetEReceiptForm({ returnToList: true });
        await Promise.all([loadEReceiptsPanel(), loadExpensesTab()]);
      } catch (err) {
        if (st) st.innerHTML = `<div class="alert alert-err">❌ ${esc(err.message)}</div>`;
      } finally {
        if (btn) btn.disabled = false;
      }
    }

    $("#btn-er-tauron-login")?.addEventListener("click", () => submitTauronLogin({ isMfa: false }));
    $("#btn-er-tauron-mfa-confirm")?.addEventListener("click", () => submitTauronLogin({ isMfa: true }));

    $("#er-account-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const st = $("#er-form-status");
      const mode = $("#er-auth-mode")?.value || "oauth_token";
      const prov = $("#er-provider")?.value || "lidl";
      const isUtilProv = prov === "myorlen" || prov === "tauron";
      const payload = {
        account_id: $("#er-acc-id")?.value ? Number($("#er-acc-id").value) : null,
        provider: prov,
        auth_mode: mode,
        label: ($("#er-label")?.value || "").trim(),
        owner_id: $("#er-owner")?.value || "przemek",
        default_scope: $("#er-scope")?.value || "HOUSEHOLD",
        default_beneficiary: $("#er-beneficiary")?.value || (isUtilProv ? "dom" : "wspolne"),
        auto_sync_interval_minutes: Number($("#er-interval")?.value || (isUtilProv ? 360 : 60)),
        enabled: !!$("#er-enabled")?.checked,
        auto_mark_shopping: isUtilProv ? false : !!$("#er-auto-shop")?.checked,
      };
      if (mode === "credentials" && prov === "myorlen") {
        const mu = ($("#er-myorlen-user")?.value || "").trim();
        const mp = $("#er-myorlen-pass")?.value || "";
        const mb = ($("#er-myorlen-base")?.value || "").trim();
        const mlr = $("#er-myorlen-linked-rec")?.value || "";
        const mag = ($("#er-myorlen-agreement")?.value || "").trim();
        if (mu) payload.username = mu;
        if (mp) payload.password = mp;
        if (mb) payload.api_base_url = mb;
        if (mlr) payload.linked_recurring_id = Number(mlr);
        if (mag) payload.agreement_number = mag;
        payload.login_mode = $("#er-myorlen-login-mode")?.value || "auto";
        payload.include_forecasts = !!$("#er-myorlen-forecasts")?.checked;
        payload.auto_book_prepaid_forecasts = $("#er-myorlen-auto-prepaid") ? !!$("#er-myorlen-auto-prepaid").checked : true;
        payload.session_keepalive_enabled = $("#er-myorlen-keepalive") ? !!$("#er-myorlen-keepalive").checked : true;
        payload.keepalive_interval_minutes = Math.max(5, Math.min(60, Number($("#er-myorlen-keepalive-min")?.value || 10)));
      } else if (mode === "credentials" && prov === "tauron") {
        const tu = ($("#er-tauron-user")?.value || "").trim();
        const tp = $("#er-tauron-pass")?.value || "";
        const tb = ($("#er-tauron-base")?.value || "").trim();
        const tlr = $("#er-tauron-linked-rec")?.value || "";
        const tppe = ($("#er-tauron-ppe")?.value || "").trim();
        const tcli = ($("#er-tauron-client")?.value || "").trim();
        if (tu) payload.username = tu;
        if (tp) payload.password = tp;
        if (tb) payload.api_base_url = tb;
        if (tlr) payload.linked_recurring_id = Number(tlr);
        if (tppe) payload.ppe_number = tppe;
        if (tcli) payload.client_number = tcli;
        payload.include_forecasts = !!$("#er-tauron-forecasts")?.checked;
        payload.auto_book_prepaid_forecasts = $("#er-tauron-auto-prepaid") ? !!$("#er-tauron-auto-prepaid").checked : true;
        payload.session_keepalive_enabled = $("#er-tauron-keepalive") ? !!$("#er-tauron-keepalive").checked : true;
        payload.keepalive_interval_minutes = Math.max(5, Math.min(60, Number($("#er-tauron-keepalive-min")?.value || 10)));
      } else if (mode === "credentials") {
        const ru = ($("#er-rossmann-user")?.value || "").trim();
        const rp = $("#er-rossmann-pass")?.value || "";
        const rb = ($("#er-rossmann-base")?.value || "").trim();
        if (ru) payload.username = ru;
        if (rp) payload.password = rp;
        if (rb) payload.api_base_url = rb;
      } else if (mode === "oauth_token") {
        const rt = ($("#er-refresh-token")?.value || "").trim();
        if (rt) payload.refresh_token = rt;
      } else if (mode === "session_token") {
        const at = ($("#er-access-token")?.value || "").trim();
        const rt = ($("#er-sess-refresh-token")?.value || "").trim();
        const ab = ($("#er-api-base")?.value || "").trim();
        const ep = ($("#er-receipts-ep")?.value || "").trim();
        const ck = ($("#er-cookie")?.value || "").trim();
        const av = ($("#er-app-version")?.value || "").trim();
        if (at) payload.access_token = at;
        if (rt) payload.refresh_token = rt;
        if (ab) payload.api_base_url = ab;
        if (ep) payload.receipts_endpoint = ep;
        if (ck) payload.cookie = ck;
        if (av) payload.app_version = av;
      } else if (mode === "imap_email") {
        payload.imap_host = ($("#er-imap-host")?.value || "").trim();
        payload.imap_port = Number($("#er-imap-port")?.value || 993);
        payload.imap_user = ($("#er-imap-user")?.value || "").trim();
        const ip = $("#er-imap-pass")?.value || "";
        if (ip) payload.imap_password = ip;
        payload.imap_folder = ($("#er-imap-folder")?.value || "INBOX").trim();
      }
      try {
        const r = await apiJson("/api/expenses/ereceipts/accounts/save", {
          method: "POST",
          body: JSON.stringify(payload),
        });
        const okHtml = `<div class="alert alert-ok">💾 Zapisano konto <strong>${esc(r.account?.label || "")}</strong>.</div>`;
        if (st) st.innerHTML = okHtml;
        if ($("#ereceipts-sync-banner")) $("#ereceipts-sync-banner").innerHTML = okHtml;
        showToast("💾 Zapisano połączone konto");
        resetEReceiptForm({ returnToList: true });
        await loadEReceiptsPanel();
      } catch (err) {
        if (st) st.innerHTML = `<div class="alert alert-err">❌ ${esc(err.message)}</div>`;
      }
    });

    const erImpInp = $("#er-imp-files");
    $("#btn-er-imp-browse")?.addEventListener("click", () => erImpInp?.click());
    erImpInp?.addEventListener("change", async () => {
      const flist = Array.from(erImpInp.files || []);
      erImpInp.value = "";
      if (!flist.length) return;
      const box = $("#er-imp-status");
      if (box) box.innerHTML = `<div class="muted-note">⏳ Importuję ${flist.length} plik(ów) e-paragonów…</div>`;
      try {
        const encoded = await Promise.all(
          flist.slice(0, 50).map(
            (file) =>
              new Promise((resolve, reject) => {
                const rd = new FileReader();
                rd.onload = () => {
                  const dataUrl = String(rd.result || "");
                  const b64 = dataUrl.includes(",") ? dataUrl.split(",", 2)[1] : "";
                  resolve({ filename: file.name, content_b64: b64 });
                };
                rd.onerror = () => reject(new Error(`Nie udało się odczytać ${file.name}`));
                rd.readAsDataURL(file);
              })
          )
        );
        const res = await apiJson("/api/expenses/ereceipts/import", {
          method: "POST",
          body: JSON.stringify({
            files: encoded,
            provider: $("#er-imp-provider")?.value || "",
            paid_by: $("#er-imp-payer")?.value || "przemek",
            beneficiary: $("#er-imp-ben")?.value || "wspolne",
            scope: $("#er-imp-scope")?.value || "HOUSEHOLD",
            auto_mark_shopping: !!$("#er-imp-autoshop")?.checked,
          }),
        });
        const unp = (res.files_unparsed || []).length ? ` • nierozpoznane: ${res.files_unparsed.join(", ")}` : "";
        const shp = res.shopping_checked_off ? ` • odhaczono z listy zakupów: ${res.shopping_checked_off}` : "";
        if (box) {
          box.innerHTML = `<div class="alert alert-ok">✅ Zaimportowano nowych e-paragonów: <strong>${res.saved_new || 0}</strong> (duplikaty pominięte: ${res.skipped_duplicate || 0}${shp}${esc(unp)}).</div>`;
        }
        showToast(`✅ Zapisano ${res.saved_new || 0} e-paragonów`);
        await loadExpensesTab();
      } catch (err) {
        if (box) box.innerHTML = `<div class="alert alert-err">❌ ${esc(err.message)}</div>`;
      }
    });

    syncEReceiptModeVisibility();
  });

  // =========================================================================
  // 3. E-PARAGONY PANEL (LIDL PLUS / MOJA BIEDRONKA / ROSSMANN / myORLEN)
  // =========================================================================

  let eReceiptAccountsCache = [];
  let eReceiptSelectedIds = new Set();
  let eReceiptSelectionInitialized = false;

  const ERECEIPT_PROVIDER_MODES = {
    lidl: { defaultMode: "oauth_token", allowed: ["oauth_token", "imap_email", "session_token"] },
    biedronka: { defaultMode: "oauth_token", allowed: ["oauth_token", "imap_email", "session_token"] },
    rossmann: { defaultMode: "credentials", allowed: ["credentials", "session_token", "imap_email"] },
    myorlen: { defaultMode: "credentials", allowed: ["credentials", "session_token", "imap_email"] },
    tauron: { defaultMode: "credentials", allowed: ["credentials", "session_token", "imap_email"] },
  };

  function getFilteredEReceiptAccounts() {
    const q = ($("#er-filter-q")?.value || "").trim().toLowerCase();
    const prov = $("#er-filter-provider")?.value || "";
    const st = $("#er-filter-status")?.value || "";
    return (eReceiptAccountsCache || []).filter((a) => {
      if (prov && !_mfMatch(a.provider || "", prov)) return false;
      if (st && !_mfMatch(a, st, { test: (acc, tok) => (tok === "disabled" ? acc.enabled === false : acc.status === tok) })) return false;
      if (q) {
        const cm = a.credentials_meta || {};
        const hay = `${a.label || ""} ${a.provider || ""} ${a.owner_id || ""} ${payerLbl(a.owner_id)} ${a.auth_mode || ""} ${cm.imap_user || ""} ${cm.username || ""} ${a.status || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }

  function renderFilteredEReceiptAccounts() {
    const listBox = $("#ereceipts-accounts-list");
    if (!listBox) return;
    const all = eReceiptAccountsCache || [];
    const filtered = getFilteredEReceiptAccounts();
    const cntEl = $("#er-filter-count");
    if (cntEl) {
      const isFilt = Boolean(($("#er-filter-q")?.value || "").trim() || $("#er-filter-provider")?.value || $("#er-filter-status")?.value);
      cntEl.textContent = isFilt ? `${filtered.length} / ${all.length} kont` : `${all.length} kont`;
      cntEl.className = `pill ${isFilt ? (filtered.length ? "pill-blue" : "pill-warn") : "pill-muted"}`;
    }
    if (!all.length) {
      listBox.innerHTML = '<div class="muted-note" style="grid-column:1/-1">Brak podłączonych kont. Dodaj konto <strong>Lidl Plus</strong>, <strong>Moja Biedronka</strong>, <strong>Rossmann PL</strong>, <strong>eBOK myORLEN</strong> lub <strong>Mój TAURON</strong> albo zaimportuj pliki JSON/HTML.</div>';
      syncEReceiptSelectionUi();
      return;
    }
    if (!filtered.length) {
      listBox.innerHTML = '<div class="muted-note" style="grid-column:1/-1">Brak kont pasujących do aktywnych filtrów.</div>';
      syncEReceiptSelectionUi();
      return;
    }
    const modeLbl = {
      oauth_token: "🔐 OAuth2 / Token",
      credentials: "🔑 Sesja logowania",
      session_token: "🪙 Token sesyjny",
      imap_email: "📧 IMAP E-mail",
    };
    listBox.innerHTML = filtered
      .map((a) => {
        const aid = Number(a.account_id);
        const isChecked = eReceiptSelectedIds.has(aid);
        const ico = a.provider === "lidl" ? "🟡" : (a.provider === "rossmann" ? "💄" : (a.provider === "myorlen" ? "🔥" : (a.provider === "tauron" ? "⚡" : "🐞")));
        const stCls = a.status === "connected" ? "pill-ok" : (a.status === "needs_reauth" ? "pill-warn" : (a.status === "error" ? "pill-err" : "pill-muted"));
        const stTxt = a.status === "connected" ? "🟢 Połączono" : (a.status === "needs_reauth" ? "🟡 Wymaga odnowienia" : (a.status === "error" ? "🔴 Błąd" : "⏳ Oczekuje"));
        const cm = a.credentials_meta || {};
        const authDetail = a.auth_mode === "imap_email"
          ? `${cm.imap_user || "?"} @ ${cm.imap_host || "?"} (${cm.imap_folder || "INBOX"})`
          : (a.provider === "myorlen"
              ? (cm.has_access_token || cm.has_automatic_login_token || cm.has_cookies
                  ? `sesja eBOK${cm.auth_method ? ` (${cm.auth_method})` : ""}${cm.username ? ` • ${cm.username}` : ""}`
                  : "brak sesji")
              : (a.provider === "tauron"
                  ? (cm.has_cookies || cm.has_cookie
                      ? `sesja Mój TAURON SSO${cm.username ? ` • ${cm.username}` : ""}${cm.ppe_number ? ` • PPE ${cm.ppe_number.slice(-6)}` : ""}`
                      : "brak sesji")
                  : (cm.has_refresh_token
                      ? "refresh_token zapisany"
                      : (cm.has_access_token
                          ? (cm.username ? `JWT zapisany (${cm.username})` : "access_token zapisany")
                          : "brak tokenu"))));
        const linkedBillPill = a.provider === "myorlen"
          ? `<span class="pill pill-warn" title="Powiązanie faktur za gaz z Opłatami zmiennymi">🔗 ${cm.linked_recurring_id ? `Opłata #${cm.linked_recurring_id}` : "Auto-link: Gaz"}</span>`
          : (a.provider === "tauron"
              ? `<span class="pill pill-warn" title="Powiązanie faktur za prąd z Opłatami zmiennymi">🔗 ${cm.linked_recurring_id ? `Opłata #${cm.linked_recurring_id}` : "Auto-link: Prąd"}</span>`
              : "");
        const utilForecastPills = (a.provider === "myorlen" || a.provider === "tauron")
          ? `${cm.auto_book_prepaid_forecasts !== false ? '<span class="pill pill-ok" title="Opłacone do przodu prognozy są automatycznie księgowane w Zaksięgowanych opłatach">⚡ Auto-prognozy</span>' : ""}${cm.pending_forecasts_count > 0 ? `<span class="pill pill-warn" title="Nieopłacone prognozy w harmonogramie (zaksięgują się automatycznie po opłaceniu)">⏳ ${cm.pending_forecasts_count} do zapł. (${fmtPln(cm.pending_forecasts_total_pln || 0)})</span>` : ""}`
          : "";
        const isKaUtil = (a.provider === "myorlen" || a.provider === "tauron") && a.auth_mode !== "imap_email";
        let keepalivePill = "";
        let keepaliveLine = "";
        if (isKaUtil) {
          const kaOn = cm.session_keepalive_enabled !== false;
          const kaMin = Math.max(5, Math.min(60, Number(cm.keepalive_interval_minutes || 10)));
          const kaStreak = Number(cm.keepalive_ok_streak || 0);
          const kaSt = cm.last_keepalive_status || "";
          const kaTipBits = [kaOn ? `Podtrzymywanie sesji w tle co ${kaMin} min (bez zapisywania hasła)` : "Podtrzymywanie sesji w tle wyłączone"];
          if (cm.last_keepalive_at) kaTipBits.push(`ostatni ping: ${fmtTime(cm.last_keepalive_at)}`);
          if (kaStreak > 0) kaTipBits.push(`seria OK: ${kaStreak}×`);
          if (cm.session_expires_hint) kaTipBits.push(`okno SSO/tokenu do ~${fmtTime(cm.session_expires_hint)}`);
          if (cm.last_keepalive_error) kaTipBits.push(`ostatni komunikat: ${cm.last_keepalive_error}`);
          if (!kaOn) {
            keepalivePill = `<span class="pill pill-muted" title="${esc(kaTipBits.join(" • "))}">💓 Keep-alive: WYŁ.</span>`;
          } else {
            const kaCls = (kaSt === "expired" || a.status === "needs_reauth" || kaSt === "error")
              ? "pill-warn"
              : (kaSt === "ok" && a.status === "connected" ? "pill-ok" : "pill-blue");
            keepalivePill = `<span class="pill ${kaCls}" title="${esc(kaTipBits.join(" • "))}">💓 Keep-alive: co ${kaMin} min${kaStreak > 0 ? ` (${kaStreak}×)` : ""}</span>`;
          }
          const metaBits = [];
          if (cm.last_keepalive_at) {
            const stIco = kaSt === "ok" ? "✓" : (kaSt === "expired" ? "wygasła" : (kaSt === "error" ? "błąd sieci" : ""));
            metaBits.push(`Keep-alive: ${fmtTime(cm.last_keepalive_at)}${stIco ? ` (${stIco})` : ""}`);
          }
          if (cm.session_expires_hint && a.status === "connected") {
            metaBits.push(`okno SSO/tokenu ~${fmtTime(cm.session_expires_hint)}`);
          }
          if (metaBits.length) keepaliveLine = metaBits.join(" • ");
        }
        const timingLine = [a.last_sync_at ? `Ostatni sync: ${fmtTime(a.last_sync_at)}` : "", keepaliveLine].filter(Boolean).join(" • ");
        return `<div class="subcard er-acc-card uni-card-item" style="display:flex;flex-direction:column;gap:6px;${isChecked ? "border-color:rgba(56,189,248,0.65)" : ""}">
          <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px;flex-wrap:wrap">
            <label style="display:flex;align-items:flex-start;gap:8px;cursor:pointer;margin:0;flex:1;min-width:0">
              <input type="checkbox" class="er-acc-chk" value="${aid}" ${isChecked ? "checked" : ""} style="margin-top:3px;width:16px;height:16px;flex-shrink:0" title="Zaznacz konto do akcji masowej / backfillu (Shift+klik zaznacza zakres)" />
              <div style="min-width:0">
                <strong>${ico} ${esc(a.label)}</strong>
                <div class="muted-note mt-4" style="font-size:11.5px">${esc(modeLbl[a.auth_mode] || a.auth_mode)} • ${esc(authDetail)}</div>
              </div>
            </label>
            <span class="pill ${stCls}">${stTxt}</span>
          </div>
          <div class="dbg-pills">
            <span class="pill pill-blue">👤 ${esc(payerLbl(a.owner_id))}</span>
            <span class="pill pill-purple">→ ${esc(benLbl(a.default_beneficiary))}</span>
            ${scopePillHtml(a.default_scope)}
            <span class="pill pill-muted">⏱ co ${a.auto_sync_interval_minutes || 60} min${a.enabled ? "" : " (WYŁ.)"}</span>
            <span class="pill pill-muted">🧾 ${a.receipts_synced_count || 0} pobranych</span>
            ${linkedBillPill}
            ${utilForecastPills}
            ${keepalivePill}
          </div>
          ${timingLine ? `<div class="muted-note" style="font-size:11px">${esc(timingLine)}</div>` : ""}
          ${a.last_error ? `<div class="alert alert-warn" style="padding:5px 8px;font-size:11.5px;margin:0">⚠️ ${esc(a.last_error)}</div>` : ""}
          <div class="btn-row mt-4">
            <button type="button" class="btn btn-primary btn-xs" data-er-sync="${aid}">🔄 Synchronizuj</button>
            ${isKaUtil ? `<button type="button" class="btn btn-secondary btn-xs" data-er-keepalive="${aid}" title="Wyślij lekki ping podtrzymujący sesję w portalu i SSO (bez pobierania faktur)">💓 Odśwież sesję</button>` : ""}
            <button type="button" class="btn btn-secondary btn-xs" data-er-edit="${aid}">✏️ Edytuj / Odnów</button>
            <button type="button" class="btn btn-danger btn-xs" data-er-del="${aid}">🗑️ Usuń</button>
          </div>
        </div>`;
      })
      .join("");
    syncEReceiptSelectionUi();
    if (window.AlfredListKit?.wireShiftSelect) {
      window.AlfredListKit.wireShiftSelect(listBox, ".er-acc-chk", () => {
        listBox.querySelectorAll(".er-acc-chk").forEach((c) => {
          const aid = Number(c.value);
          if (c.checked) eReceiptSelectedIds.add(aid);
          else eReceiptSelectedIds.delete(aid);
        });
        syncEReceiptSelectionUi();
      });
    }
  }
  window._renderFilteredEReceiptAccounts = renderFilteredEReceiptAccounts;

  function syncEReceiptSelectionUi() {
    const total = (eReceiptAccountsCache || []).length;
    const validIds = new Set((eReceiptAccountsCache || []).map((a) => Number(a.account_id)));
    for (const id of Array.from(eReceiptSelectedIds)) {
      if (!validIds.has(id)) eReceiptSelectedIds.delete(id);
    }
    const selCnt = eReceiptSelectedIds.size;
    $("#er-backfill-toolbar")?.classList.toggle("hidden", total === 0);
    const pill = $("#er-selected-count-pill");
    if (pill) {
      pill.textContent = `Zaznaczono: ${selCnt} z ${total}`;
      pill.className = selCnt > 0 ? "pill pill-blue" : "pill pill-muted";
    }
    const btn = $("#btn-ereceipts-sync-all");
    if (btn) {
      btn.disabled = selCnt === 0;
      btn.textContent = selCnt > 0 ? `🔄 Backfill zaznaczonych (${selCnt})` : "🔄 Backfill zaznaczonych (0)";
    }
    document.querySelectorAll("[data-er-bulk-act]").forEach((b) => {
      b.disabled = selCnt === 0;
    });
    document.querySelectorAll(".er-acc-chk").forEach((el) => {
      const aid = Number(el.value);
      const on = eReceiptSelectedIds.has(aid);
      el.checked = on;
      const card = el.closest(".er-acc-card");
      if (card) card.style.borderColor = on ? "rgba(56,189,248,0.65)" : "";
    });
  }

  function syncEReceiptModeVisibility({ forceDefaultMode = false } = {}) {
    const prov = $("#er-provider")?.value || "lidl";
    const modeSel = $("#er-auth-mode");
    const cfg = ERECEIPT_PROVIDER_MODES[prov] || ERECEIPT_PROVIDER_MODES.lidl;
    if (modeSel) {
      Array.from(modeSel.options || []).forEach((opt) => {
        if (!opt.dataset.baseLabel) opt.dataset.baseLabel = opt.textContent || "";
        const ok = cfg.allowed.includes(opt.value);
        opt.disabled = !ok;
        opt.textContent = ok ? opt.dataset.baseLabel : `${opt.dataset.baseLabel} — niedostępne dla tej sieci`;
      });
      if (forceDefaultMode || !cfg.allowed.includes(modeSel.value)) {
        modeSel.value = cfg.defaultMode;
      }
    }
    const mode = modeSel?.value || cfg.defaultMode;
    $("#er-mode-oauth")?.classList.toggle("hidden", mode !== "oauth_token");
    $("#er-mode-rossmann")?.classList.toggle("hidden", !(mode === "credentials" && prov === "rossmann"));
    $("#er-mode-myorlen")?.classList.toggle("hidden", !(mode === "credentials" && prov === "myorlen"));
    $("#er-mode-tauron")?.classList.toggle("hidden", !(mode === "credentials" && prov === "tauron"));
    $("#er-mode-session")?.classList.toggle("hidden", mode !== "session_token");
    $("#er-mode-imap")?.classList.toggle("hidden", mode !== "imap_email");

    // Hide shopping-list auto-checkoff toggle for utility bills (gas/electricity)
    const autoShopLbl = $("#er-auto-shop")?.closest("label");
    if (autoShopLbl) autoShopLbl.classList.toggle("hidden", prov === "myorlen" || prov === "tauron");

    const help = $("#er-oauth-help");
    if (help) {
      if (prov === "lidl") {
        help.innerHTML = "Wygeneruj link logowania <strong>Lidl Plus</strong>, zaloguj się w swojej przeglądarce (przejdź ew. SMS) i wklej końcowy adres <code>com.lidlplus.app://callback?code=…</code> albo gotowy <code>refresh_token</code> (np. z <code>lidl-plus auth</code>).";
      } else {
        help.innerHTML = "Wygeneruj link logowania <strong>Moja Biedronka (API v8)</strong>, otwórz go w przeglądarce, wpisz numer telefonu i rozwiąż captchę. <strong>Przed wpisaniem kodu SMS</strong> otwórz Narzędzia deweloperskie (<code>F12</code> → Konsola lub Sieć). Po kodzie SMS skopiuj adres <code>app://cma20.biedronka.pl?code=…</code> (lub cały komunikat <code>Failed to launch…</code> / nagłówek <code>Location:</code>) i wklej poniżej w ciągu ~60 s. Alternatywnie użyj trybu <strong>IMAP</strong> lub importu plików JSON.";
      }
    }
    const sessNote = $("#er-mode-session .muted-note");
    if (sessNote) {
      if (prov === "rossmann") {
        sessNote.innerHTML = "Wklej token Bearer JWT pobrany z przeglądarki na <code>rossmann.pl</code> (klucz <code>access_token</code>) — alternatywa dla logowania e-mail + hasło.";
      } else if (prov === "myorlen") {
        sessNote.innerHTML = "Wklej aktywny nagłówek <code>AuthToken</code> z sesji <code>ebok.myorlen.pl</code> (DevTools → Sieć) — alternatywa dla logowania hasłem / OrlenID.";
      } else if (prov === "tauron") {
        sessNote.innerHTML = "Wklej nagłówek <code>Cookie</code> z zalogowanej sesji <code>moj.tauron.pl</code> (DevTools → Sieć) — alternatywa dla logowania hasłem Keycloak SSO.";
      } else {
        sessNote.innerHTML = "Przydatne zwłaszcza dla <strong>Moja Biedronka</strong> i <strong>Lidl Plus</strong>, gdy token sesyjny pobierasz z aplikacji / przeglądarki lub chcesz wskazać aktualny adres API e-paragonów.";
      }
    }
    const lblInp = $("#er-label");
    if (lblInp && !$("#er-acc-id")?.value && !lblInp.value.trim()) {
      const ownName = payerLbl($("#er-owner")?.value || "przemek");
      lblInp.placeholder = prov === "lidl"
        ? `np. Lidl Plus — ${ownName}`
        : (prov === "rossmann"
            ? `np. Rossmann PL — ${ownName}`
            : (prov === "myorlen"
                ? `np. eBOK myORLEN (Gaz) — ${ownName}`
                : (prov === "tauron" ? `np. Mój TAURON (Prąd) — ${ownName}` : `np. Moja Biedronka — ${ownName}`)));
    }
  }

  function resetEReceiptForm({ returnToList = false } = {}) {
    if ($("#er-acc-id")) $("#er-acc-id").value = "";
    if ($("#er-oauth-state")) $("#er-oauth-state").value = "";
    if ($("#er-myorlen-mfa-state")) $("#er-myorlen-mfa-state").value = "";
    if ($("#er-tauron-mfa-state")) $("#er-tauron-mfa-state").value = "";
    if ($("#er-form-heading")) $("#er-form-heading").textContent = "➕ Podłącz lub edytuj konto Lidl / Biedronka / Rossmann / myORLEN / TAURON";
    $("#btn-er-form-reset")?.classList.add("hidden");
    $("#er-oauth-link")?.classList.add("hidden");
    $("#btn-er-oauth-copy")?.classList.add("hidden");
    $("#er-myorlen-mfa-box")?.classList.add("hidden");
    $("#er-tauron-mfa-box")?.classList.add("hidden");
    [
      "#er-label", "#er-oauth-code", "#er-refresh-token", "#er-access-token", "#er-sess-refresh-token",
      "#er-cookie", "#er-imap-pass", "#er-rossmann-user", "#er-rossmann-pass", "#er-rossmann-base",
      "#er-myorlen-user", "#er-myorlen-pass", "#er-myorlen-agreement", "#er-myorlen-base", "#er-myorlen-mfa-code",
      "#er-tauron-user", "#er-tauron-pass", "#er-tauron-ppe", "#er-tauron-client", "#er-tauron-base", "#er-tauron-mfa-code",
    ].forEach((s) => {
      if ($(s)) $(s).value = "";
    });
    if ($("#er-myorlen-linked-rec")) $("#er-myorlen-linked-rec").value = "";
    if ($("#er-myorlen-forecasts")) $("#er-myorlen-forecasts").checked = true;
    if ($("#er-myorlen-auto-prepaid")) $("#er-myorlen-auto-prepaid").checked = true;
    if ($("#er-myorlen-keepalive")) $("#er-myorlen-keepalive").checked = true;
    if ($("#er-myorlen-keepalive-min")) $("#er-myorlen-keepalive-min").value = "10";
    if ($("#er-tauron-linked-rec")) $("#er-tauron-linked-rec").value = "";
    if ($("#er-tauron-forecasts")) $("#er-tauron-forecasts").checked = true;
    if ($("#er-tauron-auto-prepaid")) $("#er-tauron-auto-prepaid").checked = true;
    if ($("#er-tauron-keepalive")) $("#er-tauron-keepalive").checked = true;
    if ($("#er-tauron-keepalive-min")) $("#er-tauron-keepalive-min").value = "10";
    syncEReceiptModeVisibility();
    if (returnToList && typeof window.switchTab === "function") {
      window.switchTab("accounts", "list");
    }
  }

  function populateEReceiptFormForEdit(accountId) {
    const acc = (eReceiptAccountsCache || []).find((a) => a.account_id === Number(accountId));
    if (!acc) return;
    if (typeof window.switchTab === "function") {
      window.switchTab("accounts", "connect");
    }
    const isUtil = acc.provider === "myorlen" || acc.provider === "tauron";
    if ($("#er-acc-id")) $("#er-acc-id").value = String(acc.account_id);
    if ($("#er-provider")) $("#er-provider").value = acc.provider || "lidl";
    if ($("#er-auth-mode")) $("#er-auth-mode").value = acc.auth_mode || ((acc.provider === "rossmann" || isUtil) ? "credentials" : "oauth_token");
    if ($("#er-label")) $("#er-label").value = acc.label || "";
    if ($("#er-owner")) $("#er-owner").value = acc.owner_id || "przemek";
    if ($("#er-beneficiary")) $("#er-beneficiary").value = acc.default_beneficiary || (isUtil ? "dom" : "wspolne");
    if ($("#er-scope")) $("#er-scope").value = acc.default_scope || "HOUSEHOLD";
    if ($("#er-interval")) $("#er-interval").value = String(acc.auto_sync_interval_minutes || 60);
    if ($("#er-enabled")) $("#er-enabled").checked = acc.enabled !== false;
    if ($("#er-auto-shop")) $("#er-auto-shop").checked = !!acc.auto_mark_shopping;
    const cm = acc.credentials_meta || {};
    if ($("#er-rossmann-user")) $("#er-rossmann-user").value = cm.username || "";
    if ($("#er-rossmann-pass")) $("#er-rossmann-pass").value = "";
    if ($("#er-rossmann-base")) $("#er-rossmann-base").value = cm.api_base_url || "";
    if ($("#er-myorlen-user")) $("#er-myorlen-user").value = cm.username || "";
    if ($("#er-myorlen-pass")) $("#er-myorlen-pass").value = "";
    if ($("#er-myorlen-base")) $("#er-myorlen-base").value = cm.api_base_url || "";
    if ($("#er-myorlen-agreement")) $("#er-myorlen-agreement").value = cm.agreement_number || "";
    if ($("#er-myorlen-linked-rec")) $("#er-myorlen-linked-rec").value = cm.linked_recurring_id ? String(cm.linked_recurring_id) : "";
    if ($("#er-myorlen-forecasts")) $("#er-myorlen-forecasts").checked = cm.include_forecasts !== false;
    if ($("#er-myorlen-auto-prepaid")) $("#er-myorlen-auto-prepaid").checked = cm.auto_book_prepaid_forecasts !== false;
    if ($("#er-myorlen-keepalive")) $("#er-myorlen-keepalive").checked = cm.session_keepalive_enabled !== false;
    if ($("#er-myorlen-keepalive-min")) $("#er-myorlen-keepalive-min").value = String(cm.keepalive_interval_minutes || 10);
    $("#er-myorlen-mfa-box")?.classList.add("hidden");
    if ($("#er-tauron-user")) $("#er-tauron-user").value = cm.username || "";
    if ($("#er-tauron-pass")) $("#er-tauron-pass").value = "";
    if ($("#er-tauron-base")) $("#er-tauron-base").value = cm.api_base_url || "";
    if ($("#er-tauron-ppe")) $("#er-tauron-ppe").value = cm.ppe_number || "";
    if ($("#er-tauron-client")) $("#er-tauron-client").value = cm.client_number || "";
    if ($("#er-tauron-linked-rec")) $("#er-tauron-linked-rec").value = cm.linked_recurring_id ? String(cm.linked_recurring_id) : "";
    if ($("#er-tauron-forecasts")) $("#er-tauron-forecasts").checked = cm.include_forecasts !== false;
    if ($("#er-tauron-auto-prepaid")) $("#er-tauron-auto-prepaid").checked = cm.auto_book_prepaid_forecasts !== false;
    if ($("#er-tauron-keepalive")) $("#er-tauron-keepalive").checked = cm.session_keepalive_enabled !== false;
    if ($("#er-tauron-keepalive-min")) $("#er-tauron-keepalive-min").value = String(cm.keepalive_interval_minutes || 10);
    $("#er-tauron-mfa-box")?.classList.add("hidden");
    if ($("#er-api-base")) $("#er-api-base").value = cm.api_base_url || "";
    if ($("#er-receipts-ep")) $("#er-receipts-ep").value = cm.receipts_endpoint || "";
    if ($("#er-app-version")) $("#er-app-version").value = cm.app_version || "";
    if ($("#er-imap-host")) $("#er-imap-host").value = cm.imap_host || "";
    if ($("#er-imap-port")) $("#er-imap-port").value = String(cm.imap_port || 993);
    if ($("#er-imap-user")) $("#er-imap-user").value = cm.imap_user || "";
    if ($("#er-imap-folder")) $("#er-imap-folder").value = cm.imap_folder || "INBOX";
    if ($("#er-form-heading")) $("#er-form-heading").textContent = `✏️ Edycja konta: ${acc.label}`;
    $("#btn-er-form-reset")?.classList.remove("hidden");
    syncEReceiptModeVisibility();
    $("#er-account-form")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  async function loadEReceiptsPanel() {
    const listBox = $("#ereceipts-accounts-list");
    if (!listBox) return;
    try {
      const data = await apiJson("/api/expenses/ereceipts/accounts");
      eReceiptAccountsCache = data.accounts || [];
      const recSel = $("#er-myorlen-linked-rec");
      if (recSel && Array.isArray(data.recurring_bills)) {
        const prevVal = recSel.value;
        const opts = ['<option value="">🔍 Auto-dopasuj opłatę „Gaz / PGNiG / myORLEN” (także dodaną później)</option>'];
        for (const r of data.recurring_bills) {
          const tag = r.is_variable_amount ? "〰️ zmienna" : "💵 stała";
          const star = r.is_gas_candidate ? "🔥 " : "";
          opts.push(`<option value="${Number(r.recurring_id)}">${star}${esc(r.title)} (${tag})${r.active === false ? " [wstrzymana]" : ""}</option>`);
        }
        recSel.innerHTML = opts.join("");
        if (prevVal) recSel.value = prevVal;
      }
      const tauRecSel = $("#er-tauron-linked-rec");
      if (tauRecSel && Array.isArray(data.recurring_bills)) {
        const prevVal = tauRecSel.value;
        const opts = ['<option value="">🔍 Auto-dopasuj opłatę „Prąd / Energia / TAURON” (także dodaną później)</option>'];
        for (const r of data.recurring_bills) {
          const tag = r.is_variable_amount ? "〰️ zmienna" : "💵 stała";
          const star = r.is_electricity_candidate ? "⚡ " : "";
          opts.push(`<option value="${Number(r.recurring_id)}">${star}${esc(r.title)} (${tag})${r.active === false ? " [wstrzymana]" : ""}</option>`);
        }
        tauRecSel.innerHTML = opts.join("");
        if (prevVal) tauRecSel.value = prevVal;
      }
      document.querySelectorAll(".ledger-vault-opt").forEach((el) => {
        el.hidden = !data.debug_mode;
      });
      if (!eReceiptAccountsCache.length) {
        eReceiptSelectedIds.clear();
      } else if (!eReceiptSelectionInitialized) {
        eReceiptSelectionInitialized = true;
        for (const a of eReceiptAccountsCache) {
          if (a.enabled !== false) eReceiptSelectedIds.add(Number(a.account_id));
        }
      }
      renderFilteredEReceiptAccounts();
      syncEReceiptModeVisibility();
      const navBadge = $("#nav-badge-accounts");
      if (navBadge) {
        const errCnt = eReceiptAccountsCache.filter((a) => a.status === "error" || a.status === "needs_reauth").length;
        const totCnt = eReceiptAccountsCache.length;
        if (errCnt > 0) {
          navBadge.textContent = `!${errCnt}`;
          navBadge.className = "nav-badge nav-badge-warn";
        } else if (totCnt > 0) {
          navBadge.textContent = String(totCnt);
          navBadge.className = "nav-badge";
        } else {
          navBadge.classList.add("hidden");
        }
      }
    } catch (err) {
      listBox.innerHTML = `<div class="alert alert-err" style="grid-column:1/-1">Błąd ładowania kont e-paragonów: ${esc(err.message)}</div>`;
    }
  }

  // =========================================================================
  // 5. PANTRY & CONSUMPTION FORECASTING (subpanel-shopping-pantry)
  // =========================================================================

  const PANTRY_CHUNK = 40;
  let pantryOverviewCache = null;
  let pantryRenderLimit = PANTRY_CHUNK;
  let pantrySort = { dataColIndex: -1, dir: "" };

  function _pantryMatchesUrgencyToken(p, tok) {
    const dp = p.detected_pattern || "recurring";
    if (tok === "recurring") return !!(p.track_consumption && dp === "recurring");
    if (tok === "urgent") return ["overdue", "soon"].includes(p.urgency);
    if (tok === "this_week") return ["overdue", "soon", "this_week"].includes(p.urgency);
    if (tok === "rare") return dp === "rare";
    if (tok === "one_off") return dp === "one_off";
    if (tok === "tracked") return !!p.track_consumption;
    if (tok === "paused") return !p.track_consumption;
    return true;
  }

  function _renderPantryTable(keepLimit = false) {
    const tbody = $("#pantry-products-tbody");
    if (!tbody || !pantryOverviewCache) return;
    if (!keepLimit) pantryRenderLimit = PANTRY_CHUNK;
    const footer = _ensureLazyFooterAfterTable(tbody, "pantry-lazy-footer");
    const urgF = $("#pantry-filter-urgency")?.value || "recurring";
    const qF = ($("#pantry-filter-q")?.value || "").trim().toLowerCase();
    const uniHandle = window.AlfredListKit?.getEnhanced?.("pantry-products-tbody");
    const uniF = uniHandle?.getFilter ? uniHandle.getFilter() : { dateFrom: "", dateTo: "" };
    const allProducts = pantryOverviewCache.products || [];
    const rows = allProducts.filter((p) => {
      const dp = p.detected_pattern || "recurring";
      if (urgF && urgF !== "all" && !_mfMatch(p, urgF, { test: _pantryMatchesUrgencyToken })) return false;
      if (qF) {
        const hay = `${p.display_name} ${p.category} ${p.last_store} ${p.reasoning} ${dp}`.toLowerCase();
        if (!hay.includes(qF)) return false;
      }
      if (uniF.dateFrom || uniF.dateTo) {
        const ms = window.AlfredListKit?.parseAnyDateMs ? window.AlfredListKit.parseAnyDateMs(p.last_purchased_at || "") : null;
        if (window.AlfredListKit?.matchesDateFilter && !window.AlfredListKit.matchesDateFilter(ms, uniF.dateFrom, uniF.dateTo)) {
          return false;
        }
      }
      return true;
    });

    if (pantrySort.dir && pantrySort.dataColIndex >= 0) {
      const col = pantrySort.dataColIndex;
      const mul = pantrySort.dir === "desc" ? -1 : 1;
      const strCmp = (a, b) => String(a || "").localeCompare(String(b || ""), "pl", { numeric: true, sensitivity: "base" }) * mul;
      const numCmp = (a, b) => {
        const na = a === null || a === undefined || Number.isNaN(Number(a)) ? null : Number(a);
        const nb = b === null || b === undefined || Number.isNaN(Number(b)) ? null : Number(b);
        if (na === null && nb === null) return 0;
        if (na === null) return 1;
        if (nb === null) return -1;
        return (na - nb) * mul;
      };
      rows.sort((a, b) => {
        if (col === 0) return strCmp(a.display_name || "", b.display_name || "");
        if (col === 1) return numCmp(a.days_until_runout, b.days_until_runout);
        if (col === 2) return strCmp(a.last_purchased_at || "", b.last_purchased_at || "");
        if (col === 3) return numCmp(a.manual_cadence_days ?? a.avg_interval_days, b.manual_cadence_days ?? b.avg_interval_days);
        if (col === 4) return strCmp(a.reasoning || "", b.reasoning || "");
        return 0;
      });
    }

    if (!rows.length) {
      tbody.innerHTML = '<tr><td colspan="6" class="muted-note">Brak produktów pasujących do filtra. Zmień filtr na <strong>„🌐 Wszystkie produkty”</strong> lub kliknij <strong>„🔄 Przelicz z paragonów i kalendarza”</strong>.</td></tr>';
      if (footer) footer.classList.add("hidden");
      if (uniHandle?.setExternalCount) uniHandle.setExternalCount(0, 0, allProducts.length);
      return;
    }

    const patBadge = (p) => {
      const dp = p.detected_pattern || "recurring";
      const isMan = p.purchase_pattern && p.purchase_pattern !== "auto";
      const suffix = isMan ? " (ręcznie)" : "";
      if (dp === "one_off") return `<span class="pill pill-muted" style="font-size:10px">🎯 Jednorazowy${suffix}</span>`;
      if (dp === "rare") return `<span class="pill pill-purple" style="font-size:10px">🗓️ Rzadki${suffix}</span>`;
      return `<span class="pill pill-blue" style="font-size:10px">🔄 Cykliczny${suffix}</span>`;
    };

    const urgBadge = (p) => {
      const dp = p.detected_pattern || "recurring";
      if (dp === "one_off") return '<span class="pill pill-muted">🎯 Jednorazowy</span>';
      if (!p.track_consumption) return '<span class="pill pill-muted">🔕 Wyciszony</span>';
      if (dp === "rare") return '<span class="pill pill-purple">🗓️ Rzadki / okazjonalny</span>';
      const dl = p.days_until_runout;
      if (dl === null || dl === undefined) return '<span class="pill pill-muted">Brak prognozy</span>';
      if (dl < 0) return `<span class="pill pill-err">🔴 Po terminie (${Math.abs(Math.round(dl))} dn.)</span>`;
      if (dl === 0) return '<span class="pill pill-err">🔴 Kończy się dziś</span>';
      if (dl <= 2) return `<span class="pill pill-warn">🟡 Za ${Math.round(dl)} dn.</span>`;
      if (dl <= 7) return `<span class="pill pill-purple">🟣 Za ${Math.round(dl)} dn.</span>`;
      return `<span class="pill pill-ok">🟢 Za ${Math.round(dl)} dn.</span>`;
    };

    const slice = rows.slice(0, pantryRenderLimit);
    tbody.innerHTML = slice
      .map((p) => {
        const cadTxt = p.manual_cadence_days
          ? `<strong>co ${p.manual_cadence_days} dn.</strong> <span class="pill pill-blue" style="font-size:10px">ręczny</span>`
          : p.avg_interval_days
          ? `~co ${p.avg_interval_days} dn. <span class="muted-note">(${Math.round((p.confidence || 0) * 100)}%)</span>`
          : '<span class="muted-note">—</span>';
        const lastTxt = p.last_purchased_at
          ? `<strong>${esc(fmtDateOnly(p.last_purchased_at))}</strong><div class="muted-note">${p.last_quantity} ${esc(p.last_unit)}${p.last_store ? ` • ${esc(p.last_store)}` : ""}</div>`
          : '<span class="muted-note">brak zakupów</span>';
        const tripHtml = p.trip_adjustment_note
          ? `<div style="font-size:11.5px;color:#fcd34d;margin-bottom:3px">${esc(p.trip_adjustment_note)}</div>`
          : "";
        const curPat = p.purchase_pattern || "auto";
        const patOpts = [
          ["auto", "✨ Auto"],
          ["recurring", "🔄 Cykliczny"],
          ["rare", "🗓️ Rzadki"],
          ["one_off", "🎯 Jednorazowy"],
        ]
          .map(([v, lbl]) => `<option value="${v}" ${curPat === v ? "selected" : ""}>${lbl}</option>`)
          .join("");
        return `<tr data-pantry-id="${p.product_id}">
          <td>
            <strong>${esc(p.display_name)}</strong> ${p.perishable ? '<span title="Produkt świeży">🥬</span>' : ""}
            <div class="dbg-pills mt-4">${patBadge(p)}</div>
            <div class="muted-note mt-4" style="font-size:11px">${esc(p.category)} • zakupów: ${p.purchase_count || 0}</div>
          </td>
          <td style="white-space:nowrap">
            <div>${urgBadge(p)}</div>
            ${p.estimated_runout_date ? `<div class="muted-note mt-4" style="font-size:11px">~${esc(fmtDateOnly(p.estimated_runout_date))}</div>` : ""}
          </td>
          <td style="white-space:nowrap" data-sort-value="${esc(p.last_purchased_at || "")}">${lastTxt}</td>
          <td style="white-space:nowrap">${cadTxt}</td>
          <td style="font-size:11.5px;max-width:340px">
            ${tripHtml}
            <div class="muted-note">${esc(p.reasoning || "")}</div>
          </td>
          <td>
            <div class="btn-row" style="gap:4px;flex-wrap:wrap">
              <select class="select-sm" style="width:auto;font-size:11px;padding:2px 6px" data-pan-pattern="${p.product_id}" title="Zmień typ zakupu (Auto / Cykliczny / Rzadki / Jednorazowy)">${patOpts}</select>
              <button type="button" class="btn btn-primary btn-xs" data-pan-to-shop="${p.product_id}" title="Dodaj teraz do Listy zakupów">🛒 +Lista</button>
              <button type="button" class="btn btn-secondary btn-xs" data-pan-edit="${p.product_id}" title="Edytuj cykl / parametry">✏️</button>
              <button type="button" class="btn btn-secondary btn-xs" data-pan-toggle="${p.product_id}" data-pan-next="${p.track_consumption ? "0" : "1"}" title="${p.track_consumption ? "Wycisz śledzenie" : "Wznów śledzenie"}">${p.track_consumption ? "🔕" : "🔔"}</button>
            </div>
          </td>
        </tr>`;
      })
      .join("");

    if (uniHandle?.setExternalCount) uniHandle.setExternalCount(slice.length, rows.length, allProducts.length);
    if (footer) {
      const rem = Math.max(0, rows.length - slice.length);
      if (rem > 0) {
        footer.classList.remove("hidden");
        footer.innerHTML = `<span class="muted-note">Wyświetlono ${slice.length} z ${rows.length} produktów (przewiń, aby doładować kolejne)</span>
          <div class="btn-row" style="gap:6px">
            <button type="button" class="btn btn-secondary btn-xs" id="btn-pantry-more">⬇ Załaduj kolejne ${Math.min(PANTRY_CHUNK, rem)}</button>
            <button type="button" class="btn btn-ghost btn-xs" id="btn-pantry-all">Pokaż wszystkie (${rows.length})</button>
          </div>`;
        $("#btn-pantry-more")?.addEventListener("click", () => {
          pantryRenderLimit += PANTRY_CHUNK;
          _renderPantryTable(true);
        });
        $("#btn-pantry-all")?.addEventListener("click", () => {
          pantryRenderLimit = rows.length;
          _renderPantryTable(true);
        });
        if (window.AlfredListKit?.observeLoadMore) {
          window.AlfredListKit.observeLoadMore(footer, () => {
            if (pantryRenderLimit < rows.length) {
              pantryRenderLimit += PANTRY_CHUNK;
              _renderPantryTable(true);
            }
          }, { rootMargin: "240px 0px" });
        }
      } else {
        footer.classList.add("hidden");
      }
    }
  }

  async function loadPantryPanel() {
    const tbody = $("#pantry-products-tbody");
    if (!tbody) return;
    try {
      const data = await apiJson("/api/pantry/overview");
      pantryOverviewCache = data;
      const s = data.summary || {};
      const pills = $("#pantry-summary-pills");
      if (pills) {
        pills.innerHTML = [
          `<span class="pill pill-blue">🔄 Cykliczne: ${s.recurring_count ?? s.tracked_count ?? 0}</span>`,
          `<span class="pill pill-purple">🗓️ Rzadkie: ${s.rare_count || 0}</span>`,
          `<span class="pill pill-muted">🎯 Jednorazowe: ${s.one_off_count || 0}</span>`,
          s.overdue_count ? `<span class="pill pill-err">🔴 Po terminie / dziś: ${s.overdue_count}</span>` : "",
          s.soon_count ? `<span class="pill pill-warn">🟡 Kończy się ≤ 2 dn.: ${s.soon_count}</span>` : "",
          s.this_week_count ? `<span class="pill pill-purple">🟣 W tym tyg.: ${s.this_week_count}</span>` : "",
          `<span class="pill pill-muted">✈️ Wyjazdy z kalendarza: ${s.trips_count || 0}</span>`,
        ]
          .filter(Boolean)
          .join("");
      }

      const trips = (data.presence_forecast || {}).trips || [];
      const vacPol = data.vacation_policy || {};
      const tBan = $("#pantry-trips-banner");
      if (tBan) {
        const vacAlert =
          vacPol.block_all || vacPol.block_perishables
            ? `<div class="alert alert-warn mb-8" style="padding:8px 12px;font-size:12.2px">
                <strong>🏖️ Blokada wakacyjna zakupów aktywna:</strong> ${esc(vacPol.reason || "")}
              </div>`
            : "";
        tBan.innerHTML =
          vacAlert +
          (trips.length
            ? `<div class="alert alert-info" style="padding:8px 12px;font-size:12.2px">
                <strong>✈️ Wyjazdy wykryte przez Agenta Kalendarza (korygują tempo zużycia):</strong>
                ${trips
                  .map(
                    (t) =>
                      `<span class="pill pill-warn" style="margin-left:6px">${esc(t.title)} (${esc(t.date_short || `${fmtDateOnly(t.start_date)}–${fmtDateOnly(t.end_date)}`)} • zużycie ${Math.round((t.factor ?? 1) * 100)}%)</span>`
                  )
                  .join("")}
              </div>`
            : '<div class="muted-note" style="font-size:12px">📅 Agent Kalendarza: brak wykrytych wyjazdów w ciągu najbliższych 30 dni (pełne tempo zużycia 100%).</div>');
      }

      const pBox = $("#pantry-proposals-box");
      const props = data.proposals || [];
      if (pBox) {
        pBox.innerHTML = props.length
          ? `<div class="subcard">
              <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px">
                <div class="dbg-sec-title" style="margin:0">🤖 Sugestie zakupów do zatwierdzenia (${props.length})</div>
                <div class="btn-row" style="gap:6px;flex-wrap:wrap;align-items:center">
                  <input type="text" class="input-sm pantry-prop-filter-q" placeholder="🔎 Filtruj sugestie…" style="width:170px" />
                  <button type="button" class="btn btn-primary btn-xs pantry-prop-filter-apply">🔎 Szukaj</button>
                  <label style="display:inline-flex;align-items:center;gap:4px;font-size:11.5px;cursor:pointer;margin:0"><input type="checkbox" class="pantry-prop-selall" /> Zaznacz widoczne</label>
                  <button type="button" class="btn btn-primary btn-xs" data-pan-prop-bulk="accept">🛒 Zatwierdź zazn./wszystkie</button>
                  <button type="button" class="btn btn-secondary btn-xs" data-pan-prop-bulk="dismiss">✖ Pomiń zazn./wszystkie</button>
                </div>
              </div>
              <div class="kv-list mt-8 pantry-prop-items">` +
            props
              .map(
                (pr) => `<div class="home-att-row uni-card-item" data-pan-prop-hay="${esc(`${pr.title || ""} ${pr.detail || ""}`.toLowerCase())}">
                  <label style="display:flex;align-items:flex-start;gap:8px;cursor:pointer;margin:0;flex:1;min-width:0">
                    <input type="checkbox" class="pantry-prop-chk" value="${pr.proposal_id}" style="margin-top:3px;width:15px;height:15px;flex-shrink:0" title="Zaznacz sugestię (Shift+klik zaznacza zakres)" />
                    <div style="min-width:0">
                      <strong>${esc(pr.title)}</strong>
                      <div class="muted-note" style="font-size:11.5px">${esc(pr.detail || "")}</div>
                    </div>
                  </label>
                  <div class="btn-row">
                    <button type="button" class="btn btn-primary btn-xs" data-pan-prop-id="${pr.proposal_id}" data-pan-prop-act="accept">🛒 Dodaj na listę</button>
                    <button type="button" class="btn btn-secondary btn-xs" data-pan-prop-id="${pr.proposal_id}" data-pan-prop-act="dismiss">✖ Pomiń</button>
                  </div>
                </div>`
              )
              .join("") +
            "</div></div>"
          : "";
        if (props.length && window.AlfredListKit?.wireShiftSelect) {
          window.AlfredListKit.wireShiftSelect(pBox, ".pantry-prop-chk");
        }
      }

      // Populate alias target select + recent alias pills
      const alSel = $("#pan-alias-prod");
      if (alSel) {
        alSel.innerHTML = (data.products || [])
          .map((p) => `<option value="${p.product_id}">${esc(p.display_name)} (${esc(p.category)})</option>`)
          .join("");
      }
      const alBox = $("#pantry-aliases-list");
      if (alBox) {
        const als = data.aliases || [];
        alBox.innerHTML = als.length
          ? als
              .slice(0, 18)
              .map(
                (a) =>
                  `<span class="pill pill-muted" style="font-size:11px" title="${esc(a.learned_by)}"><code>${esc(a.raw_sample || a.alias_norm)}</code> → ${esc(a.display_name)}</span>`
              )
              .join("")
          : '<span class="muted-note">Brak zapisanych aliasów — pojawią się automatycznie po przeliczeniu paragonów.</span>';
      }

      _renderPantryTable();
    } catch (err) {
      tbody.innerHTML = `<tr><td colspan="6" class="alert alert-err">Błąd ładowania prognozy spiżarni: ${esc(err.message)}</td></tr>`;
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    $("#btn-pantry-refresh")?.addEventListener("click", () => loadPantryPanel());
    $("#btn-pantry-recompute")?.addEventListener("click", async () => {
      const btn = $("#btn-pantry-recompute");
      if (btn) btn.disabled = true;
      try {
        const r = await apiJson("/api/pantry/recompute", { method: "POST", body: "{}" });
        showToast(`🥫 ${r.pantry?.summary || "Przeliczono spiżarnię i wyjazdy"}`);
        await loadPantryPanel();
      } catch (err) {
        showToast(err.message, true);
      } finally {
        if (btn) btn.disabled = false;
      }
    });
    if (window.AlfredListKit?.wireExplicitSearchBar) {
      window.AlfredListKit.wireExplicitSearchBar({
        controls: ["#pantry-filter-urgency", "#pantry-filter-q"],
        button: "#btn-pantry-filter-search",
        target: "#pantry-products-tbody",
        label: "⏳ Filtrowanie spiżarni…",
        onSearch: () => _renderPantryTable(false),
      });
    } else {
      $("#btn-pantry-filter-search")?.addEventListener("click", () => _renderPantryTable(false));
    }
    $("#pantry-products-tbody")?.addEventListener("uni:filterchange", () => _renderPantryTable(false));
    $("#pantry-products-tbody")?.addEventListener("uni:sortchange", (e) => {
      const d = e.detail || {};
      pantrySort = { dataColIndex: Number(d.dataColIndex ?? -1), dir: String(d.dir || "") };
      if (window.AlfredListKit?.withLoading) {
        window.AlfredListKit.withLoading("#pantry-products-tbody", () => _renderPantryTable(false), { label: "⏳ Sortowanie…", minMs: 140 });
      } else {
        _renderPantryTable(false);
      }
    });
    $("#expenses-single-tbody")?.addEventListener("uni:filterchange", () => {
      expensesSingleRenderLimit = EXP_SINGLE_CHUNK;
      _paintSingleExpensesChunk();
    });
    $("#expenses-single-tbody")?.addEventListener("uni:sortchange", (e) => {
      const d = e.detail || {};
      expensesSingleSort = { dataColIndex: Number(d.dataColIndex ?? -1), dir: String(d.dir || "") };
      expensesSingleRenderLimit = EXP_SINGLE_CHUNK;
      if (window.AlfredListKit?.withLoading) {
        window.AlfredListKit.withLoading("#expenses-single-tbody", () => _paintSingleExpensesChunk(), { label: "⏳ Sortowanie…", minMs: 140 });
      } else {
        _paintSingleExpensesChunk();
      }
    });
    $("#expenses-vehicles-tbody")?.addEventListener("uni:filterchange", () => {
      vehicleExpensesRenderLimit = VEH_EXP_CHUNK;
      _paintVehicleExpensesChunk();
    });
    $("#expenses-vehicles-tbody")?.addEventListener("uni:sortchange", (e) => {
      const d = e.detail || {};
      vehicleExpensesSort = { dataColIndex: Number(d.dataColIndex ?? -1), dir: String(d.dir || "") };
      vehicleExpensesRenderLimit = VEH_EXP_CHUNK;
      if (window.AlfredListKit?.withLoading) {
        window.AlfredListKit.withLoading("#expenses-vehicles-tbody", () => _paintVehicleExpensesChunk(), { label: "⏳ Sortowanie…", minMs: 140 });
      } else {
        _paintVehicleExpensesChunk();
      }
    });
    $("#prod-clf-dict-tbody")?.addEventListener("uni:sortchange", (e) => {
      const d = e.detail || {};
      const colKeys = ["name", "merchant", "seen", "updated", "category"];
      const key = colKeys[Number(d.dataColIndex ?? -1)] || "";
      prodClfDictState.sort = key && d.dir ? `${key}_${d.dir}` : "";
      if (window.AlfredListKit?.withLoading) {
        window.AlfredListKit.withLoading("#prod-clf-dict-tbody", () => loadProductClassifierDictionary({ append: false }), { label: "⏳ Sortowanie słownika…", minMs: 160 });
      } else {
        loadProductClassifierDictionary({ append: false });
      }
    });

    const _applyPantryPropFilter = () => {
      const box = $("#pantry-proposals-box");
      if (!box) return;
      const inp = box.querySelector(".pantry-prop-filter-q");
      const btn = box.querySelector(".pantry-prop-filter-apply");
      const itemsEl = box.querySelector(".pantry-prop-items") || box;
      if (btn) btn.classList.remove("btn-search-dirty");
      const run = () => {
        const q = (inp?.value || "").trim().toLowerCase();
        box.querySelectorAll(".pantry-prop-items > .home-att-row").forEach((row) => {
          row.classList.toggle("uni-row-hidden", Boolean(q && !String(row.dataset.panPropHay || "").includes(q)));
        });
      };
      if (window.AlfredListKit?.withLoading) {
        window.AlfredListKit.withLoading(itemsEl, run, { buttons: btn ? [btn] : [], label: "⏳ Filtrowanie…", minMs: 140 });
      } else {
        run();
      }
    };
    $("#pantry-proposals-box")?.addEventListener("input", (e) => {
      const inp = e.target.closest(".pantry-prop-filter-q");
      if (!inp) return;
      $("#pantry-proposals-box")?.querySelector(".pantry-prop-filter-apply")?.classList.add("btn-search-dirty");
    });
    $("#pantry-proposals-box")?.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && e.target.closest(".pantry-prop-filter-q")) {
        e.preventDefault();
        _applyPantryPropFilter();
      }
    });
    $("#pantry-proposals-box")?.addEventListener("click", (e) => {
      if (e.target.closest(".pantry-prop-filter-apply")) {
        _applyPantryPropFilter();
      }
    });
    $("#pantry-proposals-box")?.addEventListener("change", (e) => {
      const selAll = e.target.closest(".pantry-prop-selall");
      if (!selAll) return;
      $("#pantry-proposals-box")
        ?.querySelectorAll(".pantry-prop-chk")
        .forEach((c) => {
          if (!c.closest(".home-att-row")?.classList.contains("uni-row-hidden")) {
            c.checked = selAll.checked;
          }
        });
    });
    $("#pantry-proposals-box")?.addEventListener("click", async (e) => {
      const bulkBtn = e.target.closest("[data-pan-prop-bulk]");
      if (bulkBtn && pantryOverviewCache) {
        const act = bulkBtn.dataset.panPropBulk;
        const checkedIds = Array.from($("#pantry-proposals-box")?.querySelectorAll(".pantry-prop-chk:checked") || []).map((c) => Number(c.value));
        const visIds = Array.from($("#pantry-proposals-box")?.querySelectorAll(".pantry-prop-chk") || [])
          .filter((c) => !c.closest(".home-att-row")?.classList.contains("uni-row-hidden"))
          .map((c) => Number(c.value));
        const targetIds = checkedIds.length ? checkedIds : visIds;
        if (!targetIds.length) return;
        bulkBtn.disabled = true;
        try {
          const r = await apiJson("/api/agents/proposals/bulk", {
            method: "POST",
            body: JSON.stringify({ proposal_ids: targetIds, action: act }),
          });
          showToast(act === "accept" ? `🛒 Zatwierdzono sugestie (${r.resolved ?? targetIds.length})` : `✖ Pominięto sugestie (${r.resolved ?? targetIds.length})`);
          await loadPantryPanel();
        } catch (err) {
          showToast(err.message, true);
          bulkBtn.disabled = false;
        }
        return;
      }
      const btn = e.target.closest("[data-pan-prop-id]");
      if (!btn) return;
      btn.disabled = true;
      try {
        await apiJson("/api/agents/proposals/resolve", {
          method: "POST",
          body: JSON.stringify({ proposal_id: Number(btn.dataset.panPropId), action: btn.dataset.panPropAct }),
        });
        showToast(btn.dataset.panPropAct === "accept" ? "🛒 Dodano na listę zakupów!" : "Pominięto sugestię");
        await loadPantryPanel();
      } catch (err) {
        showToast(err.message, true);
        btn.disabled = false;
      }
    });

    $("#pantry-products-tbody")?.addEventListener("click", async (e) => {
      const addBtn = e.target.closest("[data-pan-to-shop]");
      if (addBtn) {
        addBtn.disabled = true;
        try {
          await apiJson("/api/pantry/product/add_to_shopping", {
            method: "POST",
            body: JSON.stringify({ product_id: Number(addBtn.dataset.panToShop) }),
          });
          showToast("🛒 Dodano produkt na Listę zakupów");
        } catch (err) {
          showToast(err.message, true);
        } finally {
          addBtn.disabled = false;
        }
        return;
      }
      const edBtn = e.target.closest("[data-pan-edit]");
      if (edBtn && pantryOverviewCache) {
        const prod = (pantryOverviewCache.products || []).find((x) => x.product_id === Number(edBtn.dataset.panEdit));
        if (prod) {
          if ($("#pan-prod-id")) $("#pan-prod-id").value = String(prod.product_id);
          if ($("#pan-prod-name")) $("#pan-prod-name").value = prod.display_name || "";
          if ($("#pan-prod-cat")) $("#pan-prod-cat").value = prod.category || "spiżarnia";
          if ($("#pan-prod-unit")) $("#pan-prod-unit").value = prod.default_unit || "szt";
          if ($("#pan-prod-cadence")) $("#pan-prod-cadence").value = prod.manual_cadence_days || "";
          if ($("#pan-prod-pattern")) $("#pan-prod-pattern").value = prod.purchase_pattern || "auto";
          if ($("#pan-prod-perishable")) $("#pan-prod-perishable").checked = !!prod.perishable;
          if ($("#pan-prod-auto")) $("#pan-prod-auto").checked = !!prod.auto_suggest_shopping;
          $("#btn-pan-prod-reset")?.classList.remove("hidden");
          $("#pantry-product-form")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
        }
        return;
      }
      const togBtn = e.target.closest("[data-pan-toggle]");
      if (togBtn) {
        try {
          await apiJson("/api/pantry/product/save", {
            method: "POST",
            body: JSON.stringify({ product_id: Number(togBtn.dataset.panToggle), track_consumption: togBtn.dataset.panNext === "1" }),
          });
          await loadPantryPanel();
        } catch (err) {
          showToast(err.message, true);
        }
      }
    });

    $("#pantry-products-tbody")?.addEventListener("change", async (e) => {
      const sel = e.target.closest("[data-pan-pattern]");
      if (!sel) return;
      try {
        await apiJson("/api/pantry/product/save", {
          method: "POST",
          body: JSON.stringify({
            product_id: Number(sel.dataset.panPattern),
            purchase_pattern: sel.value,
          }),
        });
        showToast("💾 Zaktualizowano typ zakupu i przeliczono prognozę");
        await loadPantryPanel();
      } catch (err) {
        showToast(err.message, true);
      }
    });

    $("#btn-pan-prod-reset")?.addEventListener("click", () => {
      if ($("#pan-prod-id")) $("#pan-prod-id").value = "";
      $("#pantry-product-form")?.reset();
      $("#btn-pan-prod-reset")?.classList.add("hidden");
    });

    $("#pantry-product-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await apiJson("/api/pantry/product/save", {
          method: "POST",
          body: JSON.stringify({
            product_id: $("#pan-prod-id")?.value ? Number($("#pan-prod-id").value) : null,
            display_name: ($("#pan-prod-name")?.value || "").trim(),
            category: $("#pan-prod-cat")?.value || "spiżarnia",
            default_unit: $("#pan-prod-unit")?.value || "szt",
            manual_cadence_days: $("#pan-prod-cadence")?.value ? Number($("#pan-prod-cadence").value) : null,
            purchase_pattern: $("#pan-prod-pattern")?.value || "auto",
            last_purchased_at: $("#pan-prod-last-date")?.value || null,
            last_quantity: $("#pan-prod-last-qty")?.value ? Number($("#pan-prod-last-qty").value) : 1,
            perishable: !!$("#pan-prod-perishable")?.checked,
            auto_suggest_shopping: !!$("#pan-prod-auto")?.checked,
          }),
        });
        showToast("💾 Zapisano produkt i przeliczono prognozę");
        if ($("#pan-prod-id")) $("#pan-prod-id").value = "";
        $("#pantry-product-form")?.reset();
        $("#btn-pan-prod-reset")?.classList.add("hidden");
        await loadPantryPanel();
      } catch (err) {
        showToast(err.message, true);
      }
    });

    $("#pantry-alias-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const r = await apiJson("/api/pantry/alias/save", {
          method: "POST",
          body: JSON.stringify({
            raw_text: ($("#pan-alias-raw")?.value || "").trim(),
            product_id: Number($("#pan-alias-prod")?.value || 0),
          }),
        });
        showToast(`🏷️ Zapisano alias → ${r.display_name}`);
        if ($("#pan-alias-raw")) $("#pan-alias-raw").value = "";
        await loadPantryPanel();
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Purchase & receipt basket category analytics controls (explicit "Szukaj"; quick preset pills apply immediately!)
    if (window.AlfredListKit?.wireExplicitSearchBar) {
      window.AlfredListKit.wireExplicitSearchBar({
        controls: ["#exp-basket-group", "#exp-basket-merchant"],
        button: "#btn-exp-basket-search",
        target: "#exp-basket-analytics-box",
        label: "⏳ Filtrowanie koszyka…",
        onSearch: () => {
          const an = expensesCache?.analytics || {};
          renderExpensesBasketSection(an.items_analytics || null, an.period_label || an.month || "");
        },
      });
    } else {
      $("#btn-exp-basket-search")?.addEventListener("click", () => {
        const an = expensesCache?.analytics || {};
        renderExpensesBasketSection(an.items_analytics || null, an.period_label || an.month || "");
      });
    }

    const shopAnSearchBar = window.AlfredListKit?.wireExplicitSearchBar
      ? window.AlfredListKit.wireExplicitSearchBar({
          controls: ["#shop-an-group", "#shop-an-merchant", "#shop-an-scope", "#shop-an-date-from", "#shop-an-date-to"],
          button: "#btn-shop-an-search",
          target: "#shop-an-content",
          label: "⏳ Analizowanie koszyka…",
          onSearch: () => {
            const df = ($("#shop-an-date-from")?.value || "").trim();
            const dtVal = ($("#shop-an-date-to")?.value || "").trim();
            if (df !== (shoppingAnalyticsState.date_from || "") || dtVal !== (shoppingAnalyticsState.date_to || "")) {
              shoppingAnalyticsState.preset = "custom";
              shoppingAnalyticsState.period_mode = df || dtVal ? "range" : "all";
              shoppingAnalyticsState.month = "";
              shoppingAnalyticsState.date_from = df;
              shoppingAnalyticsState.date_to = dtVal;
              document.querySelectorAll("[data-shop-an-preset]").forEach((b) => {
                b.classList.remove("btn-primary");
                b.classList.add("btn-secondary");
              });
            }
            return loadShoppingAnalyticsPanel();
          },
        })
      : { clearDirty: () => {} };

    document.querySelectorAll("[data-shop-an-preset]").forEach((btn) => {
      btn.addEventListener("click", () => {
        shopAnSearchBar.clearDirty();
        applyShoppingAnalyticsPreset(btn.dataset.shopAnPreset || "all");
        if (window.AlfredListKit?.withLoading) {
          window.AlfredListKit.withLoading("#shop-an-content", () => loadShoppingAnalyticsPanel(), { buttons: [btn], isChip: true, label: "⏳ Przeliczanie okresu…", minMs: 180 });
        } else {
          loadShoppingAnalyticsPanel();
        }
      });
    });
    $("#btn-shop-an-refresh")?.addEventListener("click", () => {
      shopAnSearchBar.clearDirty();
      if (window.AlfredListKit?.withLoading) {
        window.AlfredListKit.withLoading("#shop-an-content", () => loadShoppingAnalyticsPanel(), { buttons: ["#btn-shop-an-refresh"], label: "⏳ Odświeżanie…", minMs: 160 });
      } else {
        loadShoppingAnalyticsPanel();
      }
    });

    // Product Classifier (Local ML + Batched Gemini Teacher) events
    ["#prod-clf-mode", "#prod-clf-batch-size", "#prod-clf-max-batches", "#prod-clf-active-learning"].forEach((sel) => {
      $(sel)?.addEventListener("change", () => renderProductClassifierEstimate());
    });
    $("#prod-clf-auto-teach")?.addEventListener("change", async (e) => {
      try {
        await apiJson("/api/shopping/classifier/config", {
          method: "POST",
          body: JSON.stringify({
            auto_teach_enabled: Boolean(e.target.checked),
            default_batch_size: Number($("#prod-clf-batch-size")?.value || 100),
          }),
        });
        showToast(e.target.checked ? "✅ Włączono auto-douczanie po e-paragonach" : "⏸️ Wyłączono auto-douczanie po e-paragonach");
      } catch (err) {
        showToast(err.message || "Nie udało się zapisać ustawienia", true);
      }
    });
    $("#btn-prod-clf-train-gemini")?.addEventListener("click", () => runProductClassifierGeminiTrain());
    $("#btn-prod-clf-reclassify-local")?.addEventListener("click", () => runProductClassifierLocalReclassify());
    $("#prod-clf-dict-details")?.addEventListener("toggle", (e) => {
      if (e.target.open) loadProductClassifierDictionary();
    });
    if (window.AlfredListKit?.wireExplicitSearchBar) {
      window.AlfredListKit.wireExplicitSearchBar({
        controls: ["#prod-clf-dict-q", "#prod-clf-dict-src", "#prod-clf-dict-cat", "#prod-clf-dict-merch", "#prod-clf-dict-date-from", "#prod-clf-dict-date-to"],
        button: "#btn-prod-clf-dict-search",
        target: "#prod-clf-dict-tbody",
        label: "⏳ Przeszukiwanie słownika…",
        onSearch: () => loadProductClassifierDictionary(),
      });
    } else {
      $("#btn-prod-clf-dict-search")?.addEventListener("click", () => loadProductClassifierDictionary());
    }

    // Basket items lazy open + explicit "Szukaj" filter + multi-select + bulk recategorization
    document.addEventListener(
      "toggle",
      (e) => {
        const det = e.target;
        if (!det || !det.classList?.contains("basket-cat-details") || !det.open) return;
        const ctxKey = det.dataset.basketCtx || "shopping";
        const containerEl = ctxKey === "shopping" ? $("#shop-an-content") : $("#exp-basket-analytics-box");
        hydrateBasketCategoryList(det, containerEl, ctxKey);
      },
      true
    );
    document.addEventListener("click", (e) => {
      const applyFiltBtn = e.target?.closest?.(".basket-items-filter-apply");
      if (applyFiltBtn) {
        applyFiltBtn.classList.remove("btn-search-dirty");
        const ctxKey = applyFiltBtn.dataset.basketCtx || "shopping";
        const containerEl = ctxKey === "shopping" ? $("#shop-an-content") : $("#exp-basket-analytics-box");
        if (window.AlfredListKit?.withLoading) {
          window.AlfredListKit.withLoading(containerEl, () => applyBasketItemsFilter(containerEl, ctxKey), { buttons: [applyFiltBtn], label: "⏳ Filtrowanie pozycji…", minMs: 150 });
        } else {
          applyBasketItemsFilter(containerEl, ctxKey);
        }
        return;
      }
      const moreBtn = e.target?.closest?.(".basket-lazy-more, .basket-lazy-all");
      if (!moreBtn) return;
      const det = moreBtn.closest(".basket-cat-details");
      const ctxKey = moreBtn.dataset.basketCtx || "shopping";
      const containerEl = ctxKey === "shopping" ? $("#shop-an-content") : $("#exp-basket-analytics-box");
      if (!det || !containerEl) return;
      const listBox = det.querySelector(".basket-items-list");
      const cur = Number(listBox?.dataset.lazyLimit || 25);
      const nextLim = moreBtn.classList.contains("basket-lazy-all") ? Number.MAX_SAFE_INTEGER : cur + 25;
      hydrateBasketCategoryList(det, containerEl, ctxKey, { limit: nextLim });
    });
    document.addEventListener("input", (e) => {
      const inp = e.target?.closest?.(".basket-items-filter-q");
      if (!inp) return;
      const ctxKey = inp.dataset.basketCtx || "shopping";
      const containerEl = ctxKey === "shopping" ? $("#shop-an-content") : $("#exp-basket-analytics-box");
      containerEl?.querySelector(`.basket-items-filter-apply[data-basket-ctx="${ctxKey}"]`)?.classList.add("btn-search-dirty");
    });
    document.addEventListener("keydown", (e) => {
      if (e.key !== "Enter") return;
      const inp = e.target?.closest?.(".basket-items-filter-q");
      if (!inp) return;
      e.preventDefault();
      const ctxKey = inp.dataset.basketCtx || "shopping";
      const containerEl = ctxKey === "shopping" ? $("#shop-an-content") : $("#exp-basket-analytics-box");
      containerEl?.querySelector(`.basket-items-filter-apply[data-basket-ctx="${ctxKey}"]`)?.classList.remove("btn-search-dirty");
      applyBasketItemsFilter(containerEl, ctxKey);
    });
    document.addEventListener("change", (e) => {
      const srcSel = e.target?.closest?.(".basket-items-filter-src");
      if (srcSel) {
        const ctxKey = srcSel.dataset.basketCtx || "shopping";
        const containerEl = ctxKey === "shopping" ? $("#shop-an-content") : $("#exp-basket-analytics-box");
        containerEl?.querySelector(`.basket-items-filter-apply[data-basket-ctx="${ctxKey}"]`)?.classList.add("btn-search-dirty");
        return;
      }
      const catSelAll = e.target?.closest?.(".basket-cat-selall");
      if (catSelAll) {
        const ctxKey = catSelAll.dataset.basketCtx || "shopping";
        const cat = catSelAll.dataset.basketCat || "";
        const containerEl = ctxKey === "shopping" ? $("#shop-an-content") : $("#exp-basket-analytics-box");
        const box = catSelAll.closest(".basket-items-list");
        if (box) {
          box.querySelectorAll(`.basket-item-chk[data-basket-cat="${cat}"]`).forEach((c) => {
            if (!c.closest(".basket-item-line")?.classList.contains("uni-row-hidden")) {
              c.checked = catSelAll.checked;
            }
          });
        }
        syncBasketBulkBar(containerEl, ctxKey);
        return;
      }
      const itemChk = e.target?.closest?.(".basket-item-chk");
      if (itemChk) {
        const ctxKey = itemChk.dataset.basketCtx || "shopping";
        const containerEl = ctxKey === "shopping" ? $("#shop-an-content") : $("#exp-basket-analytics-box");
        syncBasketBulkBar(containerEl, ctxKey);
      }
    });
    document.addEventListener("click", async (e) => {
      const clearBtn = e.target?.closest?.(".basket-bulk-clear");
      if (clearBtn) {
        const ctxKey = clearBtn.dataset.basketCtx || "shopping";
        const containerEl = ctxKey === "shopping" ? $("#shop-an-content") : $("#exp-basket-analytics-box");
        containerEl?.querySelectorAll(`.basket-item-chk[data-basket-ctx="${ctxKey}"]`).forEach((c) => {
          c.checked = false;
        });
        syncBasketBulkBar(containerEl, ctxKey);
        return;
      }
      const applyBtn = e.target?.closest?.(".basket-bulk-apply, .basket-bulk-auto");
      if (applyBtn) {
        const ctxKey = applyBtn.dataset.basketCtx || "shopping";
        const isAuto = applyBtn.classList.contains("basket-bulk-auto");
        const containerEl = ctxKey === "shopping" ? $("#shop-an-content") : $("#exp-basket-analytics-box");
        if (!containerEl) return;
        const checked = Array.from(containerEl.querySelectorAll(`.basket-item-chk[data-basket-ctx="${ctxKey}"]:checked`));
        if (!checked.length) {
          showToast("Zaznacz przynajmniej jedną pozycję paragonu", true);
          return;
        }
        const catSel = containerEl.querySelector(`.basket-bulk-cat-sel[data-basket-ctx="${ctxKey}"]`);
        const targetCat = isAuto ? "" : (catSel?.value || "");
        if (!isAuto && !targetCat) {
          showToast("Wybierz docelową kategorię z listy obok przycisku", true);
          catSel?.focus();
          return;
        }
        applyBtn.disabled = true;
        try {
          const r = await apiJson("/api/expenses/items/recategorize-bulk", {
            method: "POST",
            body: JSON.stringify({
              item_category: targetCat,
              items: checked.map((c) => ({
                expense_id: Number(c.dataset.expId),
                item_index: Number(c.dataset.itemIdx),
              })),
            }),
          });
          showToast(
            isAuto
              ? `🤖 Przywrócono automatyczną kategorię dla ${r.updated_items || checked.length} pozycji`
              : `📌 Zmieniono kategorię dla ${r.updated_items || checked.length} pozycji i douczono lokalny ML (${r.learned_rules_count || 0} wzorców)`
          );
          if (ctxKey === "shopping") {
            await loadShoppingAnalyticsPanel();
          } else {
            await loadExpensesOverviewOnly();
          }
        } catch (err) {
          showToast(err.message || "Nie udało się masowo zmienić kategorii", true);
        } finally {
          applyBtn.disabled = false;
        }
      }
    });
    document.addEventListener("change", async (e) => {
      const sel = e.target?.closest?.(".prod-clf-dict-cat-edit");
      if (!sel) return;
      const rawName = sel.dataset.clfRaw || "";
      const merch = sel.dataset.clfMerch || "";
      const cat = sel.value || "";
      if (!rawName || !cat) return;
      try {
        await apiJson("/api/shopping/classifier/example/upsert", {
          method: "POST",
          body: JSON.stringify({ raw_name: rawName, category: cat, merchant: merch }),
        });
        showToast("📌 Zapisano ręczny wzorzec i dotrenowano lokalny ML");
        await loadShoppingAnalyticsPanel();
      } catch (err) {
        showToast(err.message || "Nie udało się zapisać wzorca", true);
      }
    });
    document.addEventListener("click", async (e) => {
      const btn = e.target?.closest?.(".prod-clf-dict-del");
      if (!btn) return;
      const normName = btn.dataset.clfDel || "";
      if (!normName) return;
      try {
        await apiJson("/api/shopping/classifier/example/delete", {
          method: "POST",
          body: JSON.stringify({ norm_name: normName }),
        });
        showToast("🗑️ Usunięto wzorzec i przeliczono lokalny ML");
        await loadProductClassifierDictionary();
        await loadProductClassifierPanel();
      } catch (err) {
        showToast(err.message || "Nie udało się usunąć wzorca", true);
      }
    });

    // Inline 1-click item recategorization inside basket analytics (both Shopping & Expenses tabs)
    document.addEventListener("change", async (e) => {
      const sel = e.target?.closest?.(".basket-item-cat-sel");
      if (!sel) return;
      const eid = Number(sel.dataset.recatExp || 0);
      const idx = Number(sel.dataset.recatIdx);
      const ctxKey = sel.dataset.recatCtx || "expenses";
      const newCat = sel.value || "";
      if (!eid || !Number.isFinite(idx)) return;
      try {
        await apiJson("/api/expenses/item/recategorize", {
          method: "POST",
          body: JSON.stringify({ expense_id: eid, item_index: idx, item_category: newCat }),
        });
        showToast(newCat ? "✅ Zaktualizowano kategorię i douczono lokalny klasyfikator" : "🤖 Przywrócono automatyczną kategorię");
        if (ctxKey === "shopping") {
          await loadShoppingAnalyticsPanel();
        } else {
          await loadExpensesOverviewOnly();
        }
      } catch (err) {
        showToast(err.message || "Nie udało się zmienić kategorii produktu", true);
      }
    });
  });

  window.AlfredLedger = {
    loadShoppingTab,
    loadShoppingAnalyticsPanel,
    loadProductClassifierPanel,
    loadProductClassifierDictionary,
    getPurchaseCategories: () => purchaseCategoriesCatalog,
    loadPantryPanel,
    loadExpensesTab,
    loadVehiclesPanel,
    loadUtilitiesPanel,
    setAddExpenseMode,
    loadEReceiptsPanel,
    refreshHouseholdPayers,
  };
})();
