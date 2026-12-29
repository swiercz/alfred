/* Alfred Dynamic Household Registry & Resident PIN Authentication Gate
 * Zero global lexical collisions (IIFE) — exposes window.AlfredHousehold & window.AlfredAuth.
 */
(function () {
  "use strict";

  const PALETTE = ["#38bdf8", "#c084fc", "#f59e0b", "#34d399", "#f472b6", "#60a5fa", "#fb7185", "#2dd4bf"];
  const LAST_RESIDENT_KEY = "alfred_last_login_resident_v1";

  const DEFAULT_HOUSEHOLD = {
    members: [
      { id: "przemek", member_id: "przemek", display_name: "Przemek", role: "adult", is_adult: true, is_child: false },
      { id: "marta", member_id: "marta", display_name: "Marta", role: "adult", is_adult: true, is_child: false },
      { id: "romek", member_id: "romek", display_name: "Romek", role: "child", is_adult: false, is_child: true },
    ],
    adults: [
      { id: "przemek", member_id: "przemek", display_name: "Przemek", role: "adult", is_adult: true, is_child: false },
      { id: "marta", member_id: "marta", display_name: "Marta", role: "adult", is_adult: true, is_child: false },
    ],
    children: [
      { id: "romek", member_id: "romek", display_name: "Romek", role: "child", is_adult: false, is_child: true },
    ],
    adult_ids: ["przemek", "marta"],
    child_ids: ["romek"],
    all_ids: ["przemek", "marta", "romek"],
    primary_adult_id: "przemek",
    primary_solo_mode: "SOLO_PRZEMEK",
    valid_scopes: ["HOUSEHOLD", "PRIVATE:przemek", "PRIVATE:marta"],
    solo_modes: [
      { value: "SOLO_PRZEMEK", owner_id: "przemek", label: "Solo Przemek" },
      { value: "SOLO_MARTA", owner_id: "marta", label: "Solo Marta" },
    ],
    beneficiaries: [
      { id: "wspolne", label: "Wspólne", icon: "👥" },
      { id: "dom", label: "Dom", icon: "🏠" },
      { id: "przemek", label: "Przemek", icon: "👤" },
      { id: "marta", label: "Marta", icon: "👤" },
      { id: "romek", label: "Romek", icon: "🧒" },
    ],
    adults_label_plus: "Przemek + Marta",
    adults_label_pair: "Przemek ↔ Marta",
    adults_label_amp: "Przemek & Marta",
  };

  function _esc(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function _cap(s) {
    const str = String(s || "").trim();
    return str ? str.charAt(0).toUpperCase() + str.slice(1) : "";
  }

  function _initials(name) {
    const parts = String(name || "?").trim().split(/\s+/).filter(Boolean);
    if (!parts.length) return "?";
    if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
    return (parts[0][0] + parts[1][0]).toUpperCase();
  }

  let _hh = DEFAULT_HOUSEHOLD;

  function _normalizeMember(m) {
    const id = String(m?.id || m?.member_id || "").trim().toLowerCase();
    const disp = String(m?.display_name || _cap(id)).trim() || _cap(id);
    const isAdult = m?.is_adult != null ? !!m.is_adult : String(m?.role || "adult").toLowerCase() !== "child";
    return {
      id,
      member_id: id,
      display_name: disp,
      role: isAdult ? "adult" : "child",
      is_adult: isAdult,
      is_child: !isAdult,
      initials: _initials(disp),
    };
  }

  function _normalizeHousehold(raw) {
    if (!raw || typeof raw !== "object") return DEFAULT_HOUSEHOLD;
    const members = Array.isArray(raw.members) && raw.members.length
      ? raw.members.map(_normalizeMember).filter((m) => m.id)
      : DEFAULT_HOUSEHOLD.members.map(_normalizeMember);
    const adults = members.filter((m) => m.is_adult);
    const children = members.filter((m) => m.is_child);
    const adultIds = adults.map((m) => m.id);
    const childIds = children.map((m) => m.id);
    const allIds = members.map((m) => m.id);
    const primary = raw.primary_adult_id || adultIds[0] || "przemek";
    const adultNames = adults.map((m) => m.display_name);
    return {
      members,
      adults,
      children,
      adult_ids: adultIds,
      child_ids: childIds,
      all_ids: allIds,
      primary_adult_id: primary,
      primary_solo_mode: raw.primary_solo_mode || `SOLO_${primary.toUpperCase()}`,
      valid_scopes: Array.isArray(raw.valid_scopes) && raw.valid_scopes.length
        ? raw.valid_scopes
        : ["HOUSEHOLD", ...adultIds.map((id) => `PRIVATE:${id}`)],
      solo_modes: adults.map((m) => ({
        value: `SOLO_${m.id.toUpperCase()}`,
        owner_id: m.id,
        label: `Solo ${m.display_name}`,
      })),
      beneficiaries: [
        { id: "wspolne", label: "Wspólne", icon: "👥" },
        { id: "dom", label: "Dom", icon: "🏠" },
        ...members.map((m) => ({
          id: m.id,
          label: m.display_name,
          icon: m.is_child ? "🧒" : "👤",
        })),
      ],
      adults_label_plus: raw.adults_label_plus || (adultNames.join(" + ") || "Domownicy"),
      adults_label_pair: raw.adults_label_pair || (adultNames.length >= 2 ? adultNames.join(" ↔ ") : (adultNames[0] || "Domownicy")),
      adults_label_amp: raw.adults_label_amp || (adultNames.join(" i ") || "Domownicy"),
    };
  }

  // Replace options inside a <select> while keeping leading special options (e.g. "", "all", "auto", "HOUSEHOLD")
  function _rebuildSelect(sel, newOpts, { keepValues = [], preserveCurrent = true, defaultVal = null } = {}) {
    if (!sel) return;
    const prev = sel.value;
    const kept = [];
    for (const opt of Array.from(sel.options)) {
      if (keepValues.includes(opt.value)) {
        kept.push({
          value: opt.value,
          text: opt.textContent,
          className: opt.className || "",
          hidden: !!opt.hidden,
        });
      }
    }
    const existingSet = new Set(kept.map((o) => o.value));
    const finalOpts = [...kept];
    for (const o of newOpts) {
      if (!existingSet.has(o.value)) {
        finalOpts.push(o);
        existingSet.add(o.value);
      }
    }
    sel.innerHTML = finalOpts
      .map((o) => {
        const cls = o.className ? ` class="${_esc(o.className)}"` : "";
        const hid = o.hidden ? " hidden" : "";
        return `<option value="${_esc(o.value)}"${cls}${hid}>${_esc(o.text)}</option>`;
      })
      .join("");
    if (preserveCurrent && prev && existingSet.has(prev)) {
      sel.value = prev;
    } else if (defaultVal != null && existingSet.has(defaultVal)) {
      sel.value = defaultVal;
    } else if (finalOpts.length) {
      sel.value = finalOpts[0].value;
    }
  }

  function _rebuildScopeSelect(sel, { format = "full", ledgerVaultClass = false } = {}) {
    if (!sel) return;
    const prev = sel.value;
    const nonPriv = [];
    const seen = new Set();
    let anyVaultHidden = false;
    for (const opt of Array.from(sel.options)) {
      if (String(opt.value || "").startsWith("PRIVATE:")) {
        if (opt.hidden) anyVaultHidden = true;
        continue;
      }
      if (!seen.has(opt.value)) {
        seen.add(opt.value);
        nonPriv.push({
          value: opt.value,
          text: opt.textContent,
          className: opt.className || "",
          hidden: !!opt.hidden,
        });
      }
    }
    const privOpts = _hh.adults.map((m) => {
      const val = `PRIVATE:${m.id}`;
      let text = `🔐 Sejf: ${m.display_name} (${val})`;
      if (format === "short") text = `🔐 ${m.display_name}`;
      else if (format === "sejf") text = `🔐 Sejf: ${m.display_name}`;
      else if (format === "code") text = `🔐 ${val}`;
      else if (format === "only") text = `🔐 Tylko ${val}`;
      return {
        value: val,
        text,
        className: ledgerVaultClass ? "ledger-vault-opt" : "",
        hidden: ledgerVaultClass ? anyVaultHidden : false,
      };
    });
    const finalOpts = [...nonPriv, ...privOpts];
    const validVals = new Set(finalOpts.map((o) => o.value));
    sel.innerHTML = finalOpts
      .map((o) => {
        const cls = o.className ? ` class="${_esc(o.className)}"` : "";
        const hid = o.hidden ? " hidden" : "";
        return `<option value="${_esc(o.value)}"${cls}${hid}>${_esc(o.text)}</option>`;
      })
      .join("");
    if (prev && validVals.has(prev)) sel.value = prev;
  }

  const Household = {
    get() {
      return _hh;
    },
    set(raw) {
      _hh = _normalizeHousehold(raw);
      this.applyToDOM();
      return _hh;
    },
    adults() {
      return _hh.adults;
    },
    children() {
      return _hh.children;
    },
    members() {
      return _hh.members;
    },
    adultIds() {
      return _hh.adult_ids;
    },
    childIds() {
      return _hh.child_ids;
    },
    allIds() {
      return _hh.all_ids;
    },
    primaryAdultId() {
      return _hh.primary_adult_id;
    },
    primarySoloMode() {
      return _hh.primary_solo_mode;
    },
    validScopes() {
      return _hh.valid_scopes;
    },
    isAdult(id) {
      const k = String(id || "").trim().toLowerCase();
      return _hh.adult_ids.includes(k);
    },
    isChild(id) {
      const k = String(id || "").trim().toLowerCase();
      return _hh.child_ids.includes(k);
    },
    isMember(id) {
      const k = String(id || "").trim().toLowerCase();
      return _hh.all_ids.includes(k);
    },
    displayName(id) {
      const k = String(id || "").trim().toLowerCase();
      if (!k) return "";
      const hit = _hh.members.find((m) => m.id === k);
      return hit ? hit.display_name : _cap(k);
    },
    initials(id) {
      return _initials(this.displayName(id));
    },
    soloModeFor(id) {
      const k = String(id || "").trim().toLowerCase() || _hh.primary_adult_id;
      return `SOLO_${k.toUpperCase()}`;
    },
    parseSoloModeOwner(mode) {
      const m = String(mode || "").trim().toUpperCase();
      if (m.startsWith("SOLO_") && m.length > 5) return m.slice(5).toLowerCase();
      return "";
    },
    vaultLabel(id) {
      const k = String(id || "").trim().toLowerCase();
      return `Sejf: ${this.displayName(k)}`;
    },
    vaultsShortSummary() {
      if (!_hh.adult_ids.length) return "PRIVATE:*";
      return `PRIVATE:${_hh.adult_ids.join(" / ")}`;
    },
    vaultsCodeHtml() {
      return _hh.adult_ids.map((id) => `<code>PRIVATE:${_esc(id)}</code>`).join(", ");
    },
    adultsLabelPlus() {
      return _hh.adults_label_plus;
    },
    adultsLabelPair() {
      return _hh.adults_label_pair;
    },
    adultsLabelAmp() {
      return _hh.adults_label_amp;
    },
    beneficiaryLabel(id) {
      const k = String(id || "").trim().toLowerCase();
      if (k === "wspolne") return "Wspólne";
      if (k === "dom") return "Dom";
      return this.displayName(k);
    },
    memberColor(id) {
      const k = String(id || "").trim().toLowerCase();
      const idx = _hh.all_ids.indexOf(k);
      if (idx >= 0) return PALETTE[idx % PALETTE.length];
      let h = 0;
      for (let i = 0; i < k.length; i++) h = ((h * 31) + k.charCodeAt(i)) >>> 0;
      return PALETTE[h % PALETTE.length];
    },
    applyToDOM() {
      const q = (s) => document.querySelector(s);
      const adultOpts = (prefix = "👤 ") =>
        _hh.adults.map((m) => ({ value: m.id, text: `${prefix}${m.display_name}` }));
      const soloOpts = (prefix = "🏠 ") =>
        _hh.solo_modes.map((sm) => ({ value: sm.value, text: `${prefix}${sm.value}` }));
      const benOpts = (prefix = "") =>
        _hh.beneficiaries.map((b) => ({ value: b.id, text: `${prefix}${b.icon} ${b.label}` }));

      // 1. Chat speaker & house mode
      const chatSp = q("#chat-speaker");
      if (chatSp) {
        const spOpts = [
          { value: "auto", text: "🧬 Auto (biometria głosu)" },
          ..._hh.adults.map((m) => ({ value: m.id, text: `👤 ${m.display_name}` })),
          ..._hh.children.map((c) => ({ value: c.id, text: `🚫 ${c.display_name} (blokada)` })),
          { value: "gosc", text: "🚫 Gość (blokada)" },
        ];
        _rebuildSelect(chatSp, spOpts, { preserveCurrent: true, defaultVal: Auth.getCurrentUserId() });
      }
      const chatHm = q("#chat-house-mode");
      if (chatHm) {
        const hmOpts = [
          ...soloOpts("🏠 "),
          { value: "FAMILY", text: `👨‍👩‍👦 FAMILY (${_hh.adults_label_plus})` },
          { value: "RELATIVES", text: "👴 RELATIVES" },
          { value: "GUESTS", text: "🎉 GUESTS" },
          { value: "STRANGERS", text: "🚪 STRANGERS" },
        ];
        _rebuildSelect(chatHm, hmOpts, { preserveCurrent: true, defaultVal: this.soloModeFor(Auth.getCurrentUserId()) });
      }

      // 2. Proactive / HPS / RAG Playground modes & speakers
      const hpsMode = q("#hps-ov-mode");
      if (hpsMode) {
        _rebuildSelect(hpsMode, [
          { value: "GUESTS", text: "🎉 GUESTS (Goście)" },
          { value: "RELATIVES", text: "👴 RELATIVES (Rodzina / Dziadkowie)" },
          { value: "CARETAKER", text: "🧸 CARETAKER (Opiekunka)" },
          { value: "FAMILY", text: `👨‍👩‍👦 FAMILY (${_hh.adults_label_plus})` },
          ...soloOpts("👤 "),
          { value: "EMPTY", text: "🚪 EMPTY (Pusty dom)" },
        ], { preserveCurrent: true });
      }
      const proHm = q("#pro-test-house-mode") || q("#pro-sim-house-mode");
      ["#pro-test-house-mode", "#pro-sim-house-mode"].forEach((id) => {
        const el = q(id);
        if (!el) return;
        _rebuildSelect(el, [
          { value: "LIVE", text: "🔴 Aktualny (LIVE z HPS)" },
          ...soloOpts("👤 "),
          { value: "FAMILY", text: `👨‍👩‍👦 FAMILY (${_hh.adults_label_plus})` },
          { value: "RELATIVES", text: "👴 RELATIVES" },
          { value: "CARETAKER", text: "🧸 CARETAKER" },
          { value: "GUESTS", text: "🎉 GUESTS" },
          { value: "STRANGERS", text: "🚪 STRANGERS" },
          { value: "EMPTY", text: "🚪 EMPTY" },
        ], { preserveCurrent: true });
      });
      const ragSp = q("#rag-test-speaker");
      if (ragSp) {
        _rebuildSelect(ragSp, adultOpts("👤 "), { preserveCurrent: true, defaultVal: Auth.getCurrentUserId() });
      }
      const ragMode = q("#rag-test-mode");
      if (ragMode) {
        _rebuildSelect(ragMode, [
          ...soloOpts(""),
          { value: "FAMILY", text: "FAMILY" },
          { value: "RELATIVES", text: "RELATIVES" },
          { value: "GUESTS", text: "GUESTS" },
          { value: "STRANGERS", text: "STRANGERS" },
        ], { preserveCurrent: true, defaultVal: this.soloModeFor(Auth.getCurrentUserId()) });
      }

      // 3. Proactive alert / test recipients
      ["#pro-alert-recipient", "#pro-test-recipient"].forEach((id) => {
        const el = q(id);
        if (!el) return;
        const opts = [
          { value: "household", text: "🏠 Kanał domowy (wszyscy)" },
          ..._hh.children.map((c) => ({ value: c.id, text: `👦 ${c.display_name} (→ kanał domowy)` })),
          ..._hh.adults.map((m) => ({ value: m.id, text: `👤 ${m.display_name} (1:1)` })),
        ];
        _rebuildSelect(el, opts, { preserveCurrent: true });
      });

      // 4. Ledger Payers (forms & filters)
      ["#exp-add-payer", "#exp-receipt-payer", "#exp-edit-payer", "#rec-add-payer", "#rec-edit-payer", "#rec-log-payer", "#er-imp-payer"].forEach((id) => {
        const el = q(id);
        if (el) _rebuildSelect(el, adultOpts("👤 "), { preserveCurrent: true, defaultVal: Auth.getCurrentUserId() });
      });
      ["#exp-filter-payer", "#rec-filter-payer", "#veh-filter-payer"].forEach((id) => {
        const el = q(id);
        if (el) _rebuildSelect(el, _hh.adults.map((m) => ({ value: m.id, text: `Płatnik: ${m.display_name}` })), { keepValues: ["", "all", "split"], preserveCurrent: true });
      });
      if (typeof window.AlfredLedger?.refreshHouseholdPayers === "function") {
        try {
          window.AlfredLedger.refreshHouseholdPayers();
        } catch (_e) {}
      }

      // 5. Ledger Beneficiaries
      ["#exp-add-ben", "#exp-edit-ben", "#rec-add-ben", "#rec-edit-ben", "#rec-log-ben", "#veh-edit-owner"].forEach((id) => {
        const el = q(id);
        if (el) _rebuildSelect(el, benOpts(""), { preserveCurrent: true, defaultVal: "wspolne" });
      });
      const recUpBen = q("#exp-receipt-ben");
      if (recUpBen) {
        _rebuildSelect(recUpBen, benOpts(""), { keepValues: ["", "all"], preserveCurrent: true });
      }
      ["#exp-filter-ben", "#rec-filter-ben"].forEach((id) => {
        const el = q(id);
        if (el) _rebuildSelect(el, benOpts("Dotyczy: "), { keepValues: ["", "all"], preserveCurrent: true });
      });

      // 6. Account / Bridge / Calendar Owners
      ["#wa-pair-user", "#fb-pair-user"].forEach((id) => {
        const el = q(id);
        if (el) _rebuildSelect(el, _hh.adults.map((m) => ({ value: m.id, text: `@${m.id}:alfred.local` })), { preserveCurrent: true, defaultVal: Auth.getCurrentUserId() });
      });
      ["#wa-imp-owner", "#fb-imp-owner", "#sig-pair-owner", "#er-owner", "#gcal-oauth-owner"].forEach((id) => {
        const el = q(id);
        if (el) _rebuildSelect(el, _hh.adults.map((m) => ({ value: m.id, text: m.display_name })), { preserveCurrent: true, defaultVal: Auth.getCurrentUserId() });
      });
      const sigPairOwner = q("#signal-pair-owner");
      if (sigPairOwner) {
        _rebuildSelect(sigPairOwner, _hh.adults.map((m) => ({ value: m.id, text: m.display_name })), { keepValues: [""], preserveCurrent: true, defaultVal: Auth.getCurrentUserId() });
      }
      const calSrcOwner = q("#cal-src-owner");
      if (calSrcOwner) {
        _rebuildSelect(calSrcOwner, _hh.adults.map((m) => ({ value: m.id, text: `👤 ${m.display_name}` })), { keepValues: ["household", ""], preserveCurrent: true });
      }
      ["#chat-scope-owner", "#chat-scopes-owner-filter"].forEach((id) => {
        const el = q(id);
        if (el) _rebuildSelect(el, _hh.adults.map((m) => ({ value: m.id, text: `👤 Sparował: ${m.display_name}` })), { keepValues: ["", "all"], preserveCurrent: true });
      });
      const bfSelOwner = q("#bf-sel-owner");
      if (bfSelOwner) {
        _rebuildSelect(bfSelOwner, _hh.adults.map((m) => ({ value: m.id, text: `🔑 Konto: ${m.display_name}` })), { keepValues: ["", "all"], preserveCurrent: true });
      }
      const bfAcc = q("#bf-account");
      if (bfAcc) {
        _rebuildSelect(bfAcc, _hh.adults.map((m) => ({ value: m.id, text: `👤 @${m.id} (wszystkie jego mostki)` })), { keepValues: ["all"], preserveCurrent: true });
      }

      // 7. Scope selects (HOUSEHOLD + PRIVATE:<adult>)
      const ledgerScopes = [
        "#shop-add-scope", "#shop-filter-scope",
        "#exp-ov-scope", "#exp-filter-scope", "#exp-single-filter-scope", "#exp-add-scope",
        "#exp-receipt-scope", "#exp-edit-scope", "#rec-add-scope", "#rec-edit-scope",
        "#veh-filter-scope", "#veh-edit-scope",
      ];
      ledgerScopes.forEach((id) => _rebuildScopeSelect(q(id), { format: "sejf", ledgerVaultClass: true }));
      ["#browse-scope", "#l3-add-scope", "#inbox-filter-scope", "#pro-alert-scope", "#pro-test-scope", "#wa-imp-scope", "#fb-imp-scope", "#cal-src-scope"].forEach((id) =>
        _rebuildScopeSelect(q(id), { format: "full" })
      );
      _rebuildScopeSelect(q("#chat-scope-filter"), { format: "only" });

      // 8. Dynamic UI labels (residents DM, solo preset chip, calendar descriptions)
      const dmChip = document.querySelector('[data-sent-cat="residents_dm"]');
      if (dmChip) {
        const dmLbl = dmChip.querySelector(".sent-seg-lbl") || dmChip;
        dmLbl.textContent = `💑 1:1 domowników (${_hh.adults_label_pair})`;
      }
      const dmOpt = document.querySelector('#sent-bf-category option[value="residents_dm"]');
      if (dmOpt) dmOpt.textContent = `💑 Czaty 1:1 domowników (${_hh.adults_label_pair})`;

      const soloChip = document.querySelector('#tab-proactive [data-hps-preset^="SOLO_"]');
      if (soloChip) {
        const uid = Auth.getCurrentUserId() || _hh.primary_adult_id;
        soloChip.setAttribute("data-hps-preset", this.soloModeFor(uid));
        soloChip.textContent = `👤 Solo ${this.displayName(uid)} (2 h)`;
      }
    },
  };

  // =========================================================================
  // RESIDENT PIN AUTHENTICATION & CONTEXTUAL SESSION
  // =========================================================================

  let _authState = {
    auth_enabled: false,
    authenticated: true,
    user: null,
    residents: [],
    session_days: 7,
  };
  let _selectedResidentId = "";
  let _pinBuffer = "";
  let _bootReadyCb = null;
  let _appBooted = false;
  let _pinSubmitting = false;

  function _greetingByHour(displayName) {
    const h = new Date().getHours();
    const who = displayName ? `, ${displayName}` : "";
    if (h >= 5 && h < 12) return `Dzień dobry${who}! Oto podsumowanie Alfreda`;
    if (h >= 12 && h < 18) return `Cześć${who}! Oto podsumowanie Alfreda`;
    return `Dobry wieczór${who}! Oto podsumowanie Alfreda`;
  }

  function _renderPinDots() {
    const dotsWrap = document.querySelector("#auth-pin-dots");
    const inp = document.querySelector("#auth-pin-input");
    if (inp && inp.value !== _pinBuffer) inp.value = _pinBuffer;
    if (!dotsWrap) return;
    const targetLen = Math.max(4, Math.min(8, _pinBuffer.length));
    let html = "";
    for (let i = 0; i < targetLen; i++) {
      const filled = i < _pinBuffer.length;
      html += `<span class="auth-pin-dot${filled ? " filled" : ""}"></span>`;
    }
    dotsWrap.innerHTML = html;
    const submitBtn = document.querySelector("#btn-auth-submit");
    if (submitBtn) submitBtn.disabled = _pinSubmitting || !_selectedResidentId || _pinBuffer.length < 4;
  }

  function _setAuthError(msg) {
    const errEl = document.querySelector("#auth-gate-error");
    if (!errEl) return;
    if (!msg) {
      errEl.textContent = "";
      errEl.classList.add("hidden");
    } else {
      errEl.textContent = msg;
      errEl.classList.remove("hidden");
    }
  }

  function _renderResidentPicker() {
    const grid = document.querySelector("#auth-resident-grid");
    if (!grid) return;
    const list = (_authState.residents && _authState.residents.length)
      ? _authState.residents
      : _hh.adults.map((m) => ({ id: m.id, display_name: m.display_name, has_pin: true }));
    if (!_selectedResidentId || !list.some((r) => r.id === _selectedResidentId)) {
      let saved = "";
      try { saved = localStorage.getItem(LAST_RESIDENT_KEY) || ""; } catch {}
      _selectedResidentId = (list.find((r) => r.id === saved && r.has_pin !== false) || list.find((r) => r.has_pin !== false) || list[0])?.id || "";
    }
    grid.innerHTML = list.map((r) => {
      const active = r.id === _selectedResidentId;
      const col = Household.memberColor(r.id);
      const disabled = r.has_pin === false;
      return `<button type="button" class="auth-resident-card${active ? " active" : ""}${disabled ? " disabled" : ""}" data-auth-resident="${_esc(r.id)}" ${disabled ? 'disabled title="Brak ustawionego PIN-u w .env"' : ""}>
        <span class="auth-avatar" style="background:${col}22;border-color:${col};color:${col}">${_esc(_initials(r.display_name || r.id))}</span>
        <span class="auth-resident-name">${_esc(r.display_name || _cap(r.id))}</span>
        ${disabled ? '<span class="auth-resident-sub">Brak PIN-u</span>' : '<span class="auth-resident-sub">Domownik</span>'}
      </button>`;
    }).join("");
    const daysLbl = document.querySelector("#auth-remember-days");
    if (daysLbl) daysLbl.textContent = String(_authState.session_days || 7);
    _renderPinDots();
  }

  function _showGate({ preselectId = null, reason = "" } = {}) {
    const gate = document.querySelector("#auth-gate-overlay");
    if (!gate) return;
    if (preselectId) _selectedResidentId = preselectId;
    _pinBuffer = "";
    _setAuthError(reason || "");
    _renderResidentPicker();
    gate.classList.remove("hidden");
    document.body.classList.add("auth-locked");
    setTimeout(() => {
      const inp = document.querySelector("#auth-pin-input");
      if (inp && window.innerWidth > 768) inp.focus();
    }, 60);
  }

  function _hideGate() {
    const gate = document.querySelector("#auth-gate-overlay");
    if (gate) gate.classList.add("hidden");
    document.body.classList.remove("auth-locked");
    _pinBuffer = "";
    _setAuthError("");
  }

  function _renderTopbarUserChip() {
    const wrap = document.querySelector("#user-session-chip");
    if (!wrap) return;
    const u = Auth.getCurrentUser();
    if (!u || !u.id) {
      wrap.classList.add("hidden");
      return;
    }
    const col = Household.memberColor(u.id);
    const disp = u.display_name || Household.displayName(u.id);
    const init = _initials(disp);
    const authOn = !!_authState.auth_enabled;
    const others = _hh.adults.filter((m) => m.id !== u.id);
    const switchBtns = others.map((m) =>
      `<button type="button" class="archive-dd-item" data-auth-switch-to="${_esc(m.id)}">🔄 Przełącz na: ${_esc(m.display_name)}</button>`
    ).join("");
    wrap.classList.remove("hidden");
    wrap.innerHTML = `
      <details class="archive-dd user-chip-dd" id="user-chip-details">
        <summary class="user-chip-summary" title="Zalogowany domownik: ${_esc(disp)}">
          <span class="user-chip-avatar" style="background:${col}28;border-color:${col};color:${col}">${_esc(init)}</span>
          <span class="user-chip-name">${_esc(disp)}</span>
          <span class="user-chip-caret">▾</span>
        </summary>
        <div class="archive-dd-menu user-chip-menu">
          <div class="user-chip-head">
            <strong>${_esc(disp)}</strong>
            <div class="muted-note">${authOn ? `🔐 Sesja aktywna (${_authState.session_days || 7} dni)` : "🔓 Logowanie PIN wyłączone"}</div>
          </div>
          ${authOn ? switchBtns : ""}
          ${authOn ? '<button type="button" class="archive-dd-item" data-auth-logout="1" style="color:var(--err)">🚪 Wyloguj</button>' : '<button type="button" class="archive-dd-item" data-auth-goto-cfg="1">⚙️ Skonfiguruj PIN-y</button>'}
        </div>
      </details>`;
  }

  function _applyUserContext() {
    const u = Auth.getCurrentUser();
    const uid = u?.id || _hh.primary_adult_id;
    const disp = u?.display_name || Household.displayName(uid);
    const greetEl = document.querySelector("#home-greeting");
    if (greetEl) greetEl.textContent = _greetingByHour(disp);

    // Contextual defaults for forms & controls (respecting saved chat prefs if auto)
    const setIfValid = (sel, val) => {
      const el = document.querySelector(sel);
      if (!el || !val) return;
      if (Array.from(el.options).some((o) => o.value === val)) el.value = val;
    };
    [
      "#exp-add-payer", "#exp-receipt-payer", "#rec-add-payer", "#er-imp-payer",
      "#er-owner", "#gcal-oauth-owner", "#wa-pair-user", "#fb-pair-user",
      "#sig-pair-owner", "#wa-imp-owner", "#fb-imp-owner", "#rag-test-speaker",
    ].forEach((sel) => setIfValid(sel, uid));

    setIfValid("#rag-test-mode", Household.soloModeFor(uid));

    // Chat speaker: keep "auto" if selected, otherwise default to logged-in resident
    const chatSp = document.querySelector("#chat-speaker");
    if (chatSp && chatSp.value !== "auto") {
      setIfValid("#chat-speaker", uid);
    }
    const chatHm = document.querySelector("#chat-house-mode");
    if (chatHm && String(chatHm.value || "").startsWith("SOLO_")) {
      setIfValid("#chat-house-mode", Household.soloModeFor(uid));
    }

    // Update HPS solo preset button
    const soloChip = document.querySelector('#tab-proactive [data-hps-preset^="SOLO_"]');
    if (soloChip) {
      soloChip.setAttribute("data-hps-preset", Household.soloModeFor(uid));
      soloChip.textContent = `👤 Solo ${disp} (2 h)`;
    }

    _renderTopbarUserChip();
    if (typeof window.updateChatContextSummary === "function") {
      try { window.updateChatContextSummary(); } catch {}
    }
  }

  async function _submitLogin() {
    if (_pinSubmitting || !_selectedResidentId || _pinBuffer.length < 4) return;
    _pinSubmitting = true;
    _setAuthError("");
    _renderPinDots();
    try {
      const remember = !!document.querySelector("#auth-remember-chk")?.checked;
      const res = await fetch("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          resident_id: _selectedResidentId,
          pin: _pinBuffer,
          remember,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        _pinBuffer = "";
        _setAuthError(data.error || `Błąd logowania (HTTP ${res.status})`);
        const card = document.querySelector(".auth-gate-card");
        if (card) {
          card.classList.remove("auth-shake");
          void card.offsetWidth;
          card.classList.add("auth-shake");
        }
        return;
      }
      try { localStorage.setItem(LAST_RESIDENT_KEY, _selectedResidentId); } catch {}
      _authState = {
        ..._authState,
        auth_enabled: true,
        authenticated: true,
        user: data.user,
        session_days: data.session_days || _authState.session_days,
      };
      if (data.household) Household.set(data.household);
      _hideGate();
      _applyUserContext();
      if (typeof window.AlfredInvalidateApiCache === "function") window.AlfredInvalidateApiCache();
      if (!_appBooted && typeof _bootReadyCb === "function") {
        _appBooted = true;
        _bootReadyCb(_authState);
      } else if (typeof window.refreshActiveTab === "function") {
        window.refreshActiveTab();
      }
      if (typeof window.showToast === "function") {
        window.showToast(`👋 Zalogowano jako ${data.user?.display_name || _selectedResidentId}`);
      }
    } catch (err) {
      _setAuthError(err?.message || "Błąd połączenia z serwerem");
    } finally {
      _pinSubmitting = false;
      _renderPinDots();
    }
  }

  function _wireGateEvents() {
    if (_wireGateEvents._wired) return;
    _wireGateEvents._wired = true;

    document.addEventListener("click", (e) => {
      const resCard = e.target.closest?.("[data-auth-resident]");
      if (resCard && !resCard.disabled) {
        _selectedResidentId = resCard.getAttribute("data-auth-resident") || "";
        _pinBuffer = "";
        _setAuthError("");
        _renderResidentPicker();
        return;
      }
      const padKey = e.target.closest?.("[data-pin-key]");
      if (padKey) {
        const k = padKey.getAttribute("data-pin-key");
        if (k === "back") {
          _pinBuffer = _pinBuffer.slice(0, -1);
          _renderPinDots();
        } else if (k === "clear") {
          _pinBuffer = "";
          _renderPinDots();
        } else if (k === "ok") {
          _submitLogin();
        } else if (/^\d$/.test(k) && _pinBuffer.length < 8) {
          _pinBuffer += k;
          _renderPinDots();
        }
        return;
      }
      const sw = e.target.closest?.("[data-auth-switch-to]");
      if (sw) {
        const dd = document.querySelector("#user-chip-details");
        if (dd) dd.open = false;
        _showGate({ preselectId: sw.getAttribute("data-auth-switch-to") });
        return;
      }
      if (e.target.closest?.("[data-auth-logout]")) {
        const dd = document.querySelector("#user-chip-details");
        if (dd) dd.open = false;
        Auth.logout();
        return;
      }
      if (e.target.closest?.("[data-auth-goto-cfg]")) {
        const dd = document.querySelector("#user-chip-details");
        if (dd) dd.open = false;
        if (typeof window.switchTab === "function") window.switchTab("system", "config");
      }
    });

    document.querySelector("#auth-pin-form")?.addEventListener("submit", (e) => {
      e.preventDefault();
      _submitLogin();
    });

    document.querySelector("#auth-pin-input")?.addEventListener("input", (e) => {
      const digits = String(e.target.value || "").replace(/\D+/g, "").slice(0, 8);
      _pinBuffer = digits;
      _setAuthError("");
      _renderPinDots();
    });

    document.addEventListener("keydown", (e) => {
      const gate = document.querySelector("#auth-gate-overlay");
      if (!gate || gate.classList.contains("hidden")) return;
      if (document.activeElement?.id === "auth-pin-input") return;
      if (/^\d$/.test(e.key) && _pinBuffer.length < 8) {
        e.preventDefault();
        _pinBuffer += e.key;
        _setAuthError("");
        _renderPinDots();
      } else if (e.key === "Backspace") {
        e.preventDefault();
        _pinBuffer = _pinBuffer.slice(0, -1);
        _renderPinDots();
      } else if (e.key === "Enter" && _pinBuffer.length >= 4) {
        e.preventDefault();
        _submitLogin();
      }
    });
  }

  const Auth = {
    getState() {
      return _authState;
    },
    isAuthenticated() {
      return !_authState.auth_enabled || !!_authState.authenticated;
    },
    getCurrentUser() {
      if (_authState.user && _authState.user.id) return _authState.user;
      const pid = _hh.primary_adult_id;
      const m = _hh.adults.find((x) => x.id === pid) || _hh.adults[0];
      return m ? { id: m.id, display_name: m.display_name, role: "adult", initials: m.initials } : { id: "przemek", display_name: "Przemek", role: "adult", initials: "PR" };
    },
    getCurrentUserId() {
      return this.getCurrentUser().id;
    },
    getCurrentUserName() {
      return this.getCurrentUser().display_name;
    },
    applyUserContext() {
      _applyUserContext();
    },
    async bootstrap(onReady) {
      _bootReadyCb = onReady;
      _wireGateEvents();
      try {
        const res = await fetch("/api/auth/status", { headers: { Accept: "application/json" } });
        const st = await res.json().catch(() => ({}));
        if (st.household) Household.set(st.household);
        _authState = {
          auth_enabled: !!st.auth_enabled,
          authenticated: st.authenticated !== false,
          user: st.user || null,
          residents: Array.isArray(st.residents) ? st.residents : [],
          session_days: Number(st.session_days || 7),
        };
        if (_authState.auth_enabled && !_authState.authenticated) {
          _showGate();
          return _authState;
        }
        _hideGate();
        _applyUserContext();
        if (!_appBooted && typeof onReady === "function") {
          _appBooted = true;
          onReady(_authState);
        }
        return _authState;
      } catch {
        // Fallback if endpoint unreachable during transient restart
        Household.applyToDOM();
        _applyUserContext();
        if (!_appBooted && typeof onReady === "function") {
          _appBooted = true;
          onReady(_authState);
        }
        return _authState;
      }
    },
    handleUnauthorized() {
      if (!_authState.auth_enabled) {
        _authState.auth_enabled = true;
      }
      _authState.authenticated = false;
      _showGate({ reason: "Sesja wygasła — podaj PIN, aby kontynuować." });
    },
    async logout() {
      try {
        await fetch("/api/auth/logout", { method: "POST" });
      } catch {}
      _authState.authenticated = false;
      _authState.user = null;
      if (typeof window.AlfredInvalidateApiCache === "function") window.AlfredInvalidateApiCache();
      _showGate({ reason: "Wylogowano pomyślnie." });
    },
  };

  window.AlfredHousehold = Household;
  window.AlfredAuth = Auth;
})();
