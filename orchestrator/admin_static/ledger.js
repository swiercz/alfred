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
  const scopePillHtml = (sc, fl) =>
    typeof window.scopePillHtml === "function" ? window.scopePillHtml(sc, fl) : `<span class="pill pill-ok">${esc(sc)}</span>`;

  const CADENCE_LABELS = {
    daily: "Codziennie",
    weekly: "Co tydzień",
    monthly: "Co miesiąc",
    quarterly: "Co kwartał",
    yearly: "Co rok",
  };

  function fmtPln(val, cur = "PLN") {
    const n = Number(val || 0);
    const s = n.toLocaleString("pl-PL", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    return (cur || "PLN").toUpperCase() === "PLN" ? `${s} zł` : `${s} ${cur}`;
  }

  function currentMonthIso() {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
  }

  function todayIso() {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  }

  let shoppingCache = null;
  let expensesCache = null;

  // =========================================================================
  // 1. SHOPPING LIST TAB (#tab-shopping)
  // =========================================================================

  async function loadShoppingTab() {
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

    // Update store filter dropdown preserving selection
    const storeSel = $("#shop-filter-store");
    if (storeSel && Array.isArray(data.stores)) {
      const curVal = storeSel.value || "all";
      const opts = ['<option value="all">Wszystkie sklepy</option>'].concat(
        data.stores.map((st) => `<option value="${esc(st)}">${esc(st)}</option>`)
      );
      storeSel.innerHTML = opts.join("");
      storeSel.value = data.stores.includes(curVal) ? curVal : "all";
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

  async function loadExpensesTab(subtab = null) {
    const monthInp = $("#exp-month-picker");
    if (monthInp && !monthInp.value) monthInp.value = currentMonthIso();
    const dateInp = $("#exp-add-date");
    if (dateInp && !dateInp.value) dateInp.value = todayIso();

    const month = monthInp?.value || currentMonthIso();
    const scope = $("#exp-filter-scope")?.value || "";
    const cat = $("#exp-filter-cat")?.value || "all";
    const payer = $("#exp-filter-payer")?.value || "all";
    const qs = new URLSearchParams({ month });
    if (scope) qs.set("scope", scope);
    if (cat && cat !== "all") qs.set("category", cat);
    if (payer && payer !== "all") qs.set("paid_by", payer);

    try {
      const data = await apiJson(`/api/expenses/overview?${qs.toString()}`);
      expensesCache = data;
      renderExpensesOverview(data);
      renderSingleExpensesTable(data);
      renderRecurringExpensesTable(data);
    } catch (err) {
      const kpi = $("#exp-kpi-cards");
      if (kpi) kpi.innerHTML = `<div class="alert alert-err" style="grid-column:1/-1">Błąd ładowania wydatków: ${esc(err.message)}</div>`;
    }
  }

  function renderExpensesOverview(data) {
    const an = data.analytics || {};
    document.querySelectorAll(".ledger-vault-opt").forEach((el) => {
      el.hidden = !data.debug_mode;
    });

    const kpi = $("#exp-kpi-cards");
    if (kpi) {
      kpi.innerHTML = `
        <div class="kpi-card">
          <div class="kpi-title">💰 Suma w miesiącu (${esc(an.month || "")})</div>
          <div class="kpi-value">${fmtPln(an.total_pln)}</div>
          <div class="kpi-sub">Wpisów: ${an.expenses_count ?? 0}</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-title">🧾 Wydatki pojedyncze</div>
          <div class="kpi-value">${fmtPln(an.one_off_pln)}</div>
          <div class="kpi-sub">Zakupy, paragony, wyjścia</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-title">🔁 Powtarzalne zaksięgowane</div>
          <div class="kpi-value">${fmtPln(an.recurring_actual_pln)}</div>
          <div class="kpi-sub">Z aktywnych reguł (${an.recurring_active_count ?? 0})</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-title">📅 Stałe zobowiązania / mies.</div>
          <div class="kpi-value">${fmtPln(an.recurring_monthly_commitment_pln)}</div>
          <div class="kpi-sub">Znormalizowane (mies./kwart./roczne)</div>
        </div>
      `;
    }

    const catBox = $("#exp-categories-bars");
    if (catBox) {
      const cats = an.by_category || [];
      if (!cats.length) {
        catBox.innerHTML = `<div class="muted-note">Brak wydatków w wybranym miesiącu (${esc(an.month)}).</div>`;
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

    const payerBox = $("#exp-payers-box");
    if (payerBox) {
      const payers = an.by_payer || [];
      payerBox.innerHTML = payers.length
        ? payers
            .map((p) => `<span class="pill pill-blue">👤 ${esc(p.paid_by)}: <strong>${fmtPln(p.amount)}</strong></span>`)
            .join("")
        : `<span class="muted-note">Brak danych płatników w tym miesiącu.</span>`;
    }

    const trendBox = $("#exp-trend-chart");
    if (trendBox) {
      const tr = an.trend || [];
      const maxV = Math.max(1, ...tr.map((x) => Number(x.total_pln || 0)));
      const w = 440;
      const h = 140;
      const bw = Math.floor((w - 20) / Math.max(1, tr.length));
      const bars = tr
        .map((pt, i) => {
          const val = Number(pt.total_pln || 0);
          const bh = Math.max(3, Math.round((val / maxV) * 88));
          const x = 14 + i * bw;
          const y = 104 - bh;
          const isCur = pt.month === an.month;
          return `<g>
            <rect x="${x + 6}" y="${y}" width="${Math.max(18, bw - 18)}" height="${bh}" rx="4" fill="${isCur ? "#38bdf8" : "#64748b"}" opacity="${isCur ? "1" : "0.75"}"/>
            <text x="${x + bw / 2 - 3}" y="${y - 5}" text-anchor="middle" fill="#cbd5e1" font-size="10">${val > 0 ? Math.round(val) : "0"}</text>
            <text x="${x + bw / 2 - 3}" y="124" text-anchor="middle" fill="#94a3b8" font-size="10">${esc(pt.month.slice(2))}</text>
          </g>`;
        })
        .join("");
      trendBox.innerHTML = `<svg viewBox="0 0 ${w} ${h}" style="width:100%;max-width:480px;height:140px;display:block">${bars}</svg>`;
    }

    const upBox = $("#exp-upcoming-list");
    if (upBox) {
      const ups = an.upcoming_14d || [];
      if (!ups.length) {
        upBox.innerHTML = `<div class="muted-note">Brak stałych płatności w najbliższych 14 dniach.</div>`;
      } else {
        upBox.innerHTML = ups
          .map((u) => {
            const dLbl = u.days_until === 0 ? "dzisiaj" : u.days_until === 1 ? "jutro" : u.days_until < 0 ? `${Math.abs(u.days_until)} dni po terminie` : `za ${u.days_until} dni`;
            return `<div class="kv-row">
              <span><strong>${esc(u.title)}</strong> <span class="pill ${u.days_until <= 2 ? "pill-warn" : "pill-muted"}">${esc(u.next_due_date)} (${esc(dLbl)})</span></span>
              <span><strong>${fmtPln(u.amount, u.currency)}</strong> <button type="button" class="btn btn-secondary btn-sm" data-rec-log-now="${u.recurring_id}" style="margin-left:6px">💸 Zaksięguj</button></span>
            </div>`;
          })
          .join("");
      }
    }
  }

  function renderSingleExpensesTable(data) {
    const tbody = $("#expenses-single-tbody");
    if (!tbody) return;
    const rows = data.expenses || [];
    if (!rows.length) {
      tbody.innerHTML = `<tr><td colspan="7" class="muted-note">Brak wydatków w wybranym okresie. Dodaj wydatek powyżej lub wyślij zdjęcie paragonu do Alfreda na Signalu!</td></tr>`;
      return;
    }
    tbody.innerHTML = rows
      .map((ex) => {
        const recBtn = ex.receipt_asset_uri
          ? `<button type="button" class="btn btn-secondary btn-sm" data-exp-receipt-id="${ex.expense_id}" title="Podgląd zapisanego lokalnie paragonu i pozycji OCR">🧾 Paragon</button>`
          : "";
        const recTag = ex.recurring_id ? ' <span class="pill pill-purple" style="font-size:10px;padding:1px 5px">🔁 stały</span>' : "";
        const l3Tag = ex.l3_fact_id ? ` <span class="pill pill-muted" style="font-size:10px;padding:1px 5px">🧠 L3 #${ex.l3_fact_id}</span>` : "";
        return `<tr data-exp-id="${ex.expense_id}">
          <td style="white-space:nowrap">${esc(ex.expense_date || "—")}</td>
          <td>
            <div style="font-weight:600">${esc(ex.title)}${recTag}</div>
            ${ex.merchant ? `<div class="muted-note" style="font-size:11px">🏪 ${esc(ex.merchant)}</div>` : ""}
            ${ex.notes ? `<div class="muted-note" style="font-size:11px">${esc(ex.notes)}</div>` : ""}
          </td>
          <td style="white-space:nowrap"><strong>${fmtPln(ex.amount, ex.currency)}</strong></td>
          <td><span class="pill pill-muted">${esc(ex.category)}</span></td>
          <td><span class="pill pill-blue">${esc(ex.paid_by)}</span><div class="muted-note" style="font-size:11px">${esc(ex.source)}</div></td>
          <td>${scopePillHtml(ex.scope)}${l3Tag}</td>
          <td style="white-space:nowrap">
            <div class="btn-row" style="gap:4px">
              ${recBtn}
              <button type="button" class="btn btn-secondary btn-sm" data-exp-edit="${ex.expense_id}" title="Edytuj">✏️</button>
              <button type="button" class="btn btn-danger btn-sm" data-exp-del="${ex.expense_id}" title="Usuń">🗑️</button>
            </div>
          </td>
        </tr>`;
      })
      .join("");
  }

  function renderRecurringExpensesTable(data) {
    const tbody = $("#expenses-recurring-tbody");
    if (!tbody) return;
    const rows = data.recurring || [];
    if (!rows.length) {
      tbody.innerHTML = `<tr><td colspan="7" class="muted-note">Brak zdefiniowanych wydatków powtarzalnych (np. czynsz, przedszkole, internet, subskrypcje). Dodaj pierwszy powyżej!</td></tr>`;
      return;
    }
    tbody.innerHTML = rows
      .map((r) => {
        const cadLbl = CADENCE_LABELS[r.cadence] || r.cadence;
        const domLbl = r.day_of_month ? ` (dzień ${r.day_of_month}.)` : "";
        return `<tr data-rec-id="${r.recurring_id}" style="${r.active ? "" : "opacity:.55"}">
          <td style="white-space:nowrap"><strong>${esc(r.next_due_date || "—")}</strong></td>
          <td>
            <div style="font-weight:600">${esc(r.title)}</div>
            ${r.merchant ? `<div class="muted-note" style="font-size:11px">🏪 ${esc(r.merchant)}</div>` : ""}
            ${r.notes ? `<div class="muted-note" style="font-size:11px">${esc(r.notes)}</div>` : ""}
          </td>
          <td style="white-space:nowrap">
            <strong>${fmtPln(r.amount, r.currency)}</strong>
            <div class="muted-note" style="font-size:11px">~${fmtPln(r.monthly_equivalent, r.currency)}/mies.</div>
          </td>
          <td><span class="pill pill-purple">${esc(cadLbl)}${esc(domLbl)}</span><div class="muted-note" style="font-size:11px">${r.auto_log ? "⚙️ Auto-księgowanie" : "🔔 Tylko przypomnienie"} • -${r.remind_days_before}d</div></td>
          <td><span class="pill pill-muted">${esc(r.category)}</span> • <span class="pill pill-blue">${esc(r.paid_by)}</span></td>
          <td>${scopePillHtml(r.scope)} ${r.active ? '<span class="pill pill-ok">Aktywny</span>' : '<span class="pill pill-muted">Wstrzymany</span>'}</td>
          <td style="white-space:nowrap">
            <div class="btn-row" style="gap:4px">
              <button type="button" class="btn btn-primary btn-sm" data-rec-log-now="${r.recurring_id}" title="Zaksięguj bieżącą ratę teraz">💸</button>
              <button type="button" class="btn btn-secondary btn-sm" data-rec-toggle="${r.recurring_id}" data-next-active="${r.active ? "0" : "1"}" title="${r.active ? "Wstrzymaj" : "Aktywuj"}">${r.active ? "⏸️" : "▶️"}</button>
              <button type="button" class="btn btn-danger btn-sm" data-rec-del="${r.recurring_id}" title="Usuń">🗑️</button>
            </div>
          </td>
        </tr>`;
      })
      .join("");
  }

  function showReceiptPreview(expenseId) {
    const box = $("#exp-receipt-preview");
    if (!box || !expensesCache) return;
    const ex = (expensesCache.expenses || []).find((x) => x.expense_id === Number(expenseId));
    if (!ex) return;
    const imgUrl = `/api/assets/local?uri=${encodeURIComponent(ex.receipt_asset_uri || "")}`;
    const itemsHtml = (ex.items || []).length
      ? `<ul style="margin:6px 0 0 18px;font-size:12px">${ex.items
          .map((it) => `<li>${esc(typeof it === "object" ? `${it.name || "?"} — ${it.price ?? ""}` : String(it))}</li>`)
          .join("")}</ul>`
      : "";
    box.innerHTML = `<div class="alert alert-info" style="display:flex;gap:14px;align-items:flex-start;flex-wrap:wrap">
      <a href="${imgUrl}" target="_blank" rel="noopener"><img src="${imgUrl}&thumb=1" alt="Paragon" style="max-width:160px;max-height:220px;border-radius:8px;border:1px solid var(--border)" /></a>
      <div style="flex:1;min-width:200px">
        <div style="display:flex;justify-content:space-between;align-items:center">
          <strong>🧾 ${esc(ex.title)} — ${fmtPln(ex.amount, ex.currency)} (${esc(ex.expense_date)})</strong>
          <button type="button" class="btn btn-secondary btn-sm" id="btn-exp-receipt-close">✕ Zamknij</button>
        </div>
        <div class="muted-note mt-4">Plik lokalny na hoście: <code>${esc(ex.receipt_asset_uri)}</code></div>
        ${itemsHtml}
      </div>
    </div>`;
  }

  // =========================================================================
  // 3. EVENT WIRING
  // =========================================================================

  document.addEventListener("DOMContentLoaded", () => {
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

    ["#shop-filter-status", "#shop-filter-cat", "#shop-filter-store", "#shop-filter-scope"].forEach((sel) => {
      $(sel)?.addEventListener("change", () => loadShoppingTab());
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

    // Expenses filters & forms
    ["#exp-month-picker", "#exp-filter-scope", "#exp-filter-cat", "#exp-filter-payer"].forEach((sel) => {
      $(sel)?.addEventListener("change", () => loadExpensesTab());
    });

    $("#exp-add-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await apiJson("/api/expenses/add", {
          method: "POST",
          body: JSON.stringify({
            title: ($("#exp-add-title")?.value || "").trim(),
            amount: ($("#exp-add-amount")?.value || "").trim(),
            category: $("#exp-add-cat")?.value || "",
            merchant: ($("#exp-add-merchant")?.value || "").trim(),
            paid_by: $("#exp-add-payer")?.value || "przemek",
            expense_date: $("#exp-add-date")?.value || todayIso(),
            scope: $("#exp-add-scope")?.value || "HOUSEHOLD",
            notes: ($("#exp-add-notes")?.value || "").trim(),
          }),
        });
        $("#exp-add-title").value = "";
        $("#exp-add-amount").value = "";
        if ($("#exp-add-merchant")) $("#exp-add-merchant").value = "";
        if ($("#exp-add-notes")) $("#exp-add-notes").value = "";
        showToast("💸 Zapisano wydatek");
        await loadExpensesTab();
      } catch (err) {
        showToast(err.message, true);
      }
    });

    $("#rec-add-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await apiJson("/api/expenses/recurring/add", {
          method: "POST",
          body: JSON.stringify({
            title: ($("#rec-add-title")?.value || "").trim(),
            amount: ($("#rec-add-amount")?.value || "").trim(),
            category: $("#rec-add-cat")?.value || "dom i rachunki",
            merchant: ($("#rec-add-merchant")?.value || "").trim(),
            cadence: $("#rec-add-cadence")?.value || "monthly",
            day_of_month: ($("#rec-add-dom")?.value || "").trim() || null,
            paid_by: $("#rec-add-payer")?.value || "household",
            scope: $("#rec-add-scope")?.value || "HOUSEHOLD",
            auto_log: !!$("#rec-add-autolog")?.checked,
            remind_days_before: Number($("#rec-add-remind")?.value || 3),
            notes: ($("#rec-add-notes")?.value || "").trim(),
          }),
        });
        $("#rec-add-title").value = "";
        $("#rec-add-amount").value = "";
        if ($("#rec-add-merchant")) $("#rec-add-merchant").value = "";
        if ($("#rec-add-notes")) $("#rec-add-notes").value = "";
        showToast("🔁 Dodano wydatek powtarzalny");
        await loadExpensesTab();
      } catch (err) {
        showToast(err.message, true);
      }
    });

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

      const eRec = t.closest("[data-exp-receipt-id]");
      if (eRec) {
        showReceiptPreview(Number(eRec.dataset.expReceiptId));
        return;
      }
      if (t.id === "btn-exp-receipt-close") {
        const box = $("#exp-receipt-preview");
        if (box) box.innerHTML = "";
        return;
      }

      const eEdit = t.closest("[data-exp-edit]");
      if (eEdit) {
        const eid = Number(eEdit.dataset.expEdit);
        const cur = (expensesCache?.expenses || []).find((x) => x.expense_id === eid);
        if (!cur) return;
        const nTitle = window.prompt("Opis wydatku:", cur.title);
        if (nTitle === null) return;
        const nAmt = window.prompt("Kwota (PLN):", String(cur.amount));
        if (nAmt === null) return;
        const nCat = window.prompt("Kategoria:", cur.category);
        if (nCat === null) return;
        try {
          await apiJson("/api/expenses/update", {
            method: "POST",
            body: JSON.stringify({ expense_id: eid, title: nTitle, amount: nAmt, category: nCat }),
          });
          showToast("Zaktualizowano wydatek");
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

      const rLog = t.closest("[data-rec-log-now]");
      if (rLog) {
        try {
          await apiJson("/api/expenses/recurring/bulk", {
            method: "POST",
            body: JSON.stringify({ recurring_ids: [Number(rLog.dataset.recLogNow)], action: "log_now" }),
          });
          showToast("💸 Zaksięgowano bieżącą płatność i przesunięto termin");
          await loadExpensesTab();
        } catch (err) {
          showToast(err.message, true);
        }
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
      }
    });
  });

  window.AlfredLedger = {
    loadShoppingTab,
    loadExpensesTab,
  };
})();
