/* Alfred Admin Workspace Module:
 *  - Alfred Memory MCP Server management & live tool tester
 *  - Person 360° Unified Slide-Over Drawer
 *  - Queue, Cron Schedule & PriorityGuard (P0 > P1 > P2) Center
 *  - A/B TTS Synthesizer Comparator
 *  - Router E5 Training Examples Editor
 *  - Knowledge Inbox Automatic Hygiene Rules
 *  - Automatic Pre-Destructive Safety Snapshots & 1-Click Undo
 *  - Chat Split-View Debug Inspector + Replay Before/After Diff
 *  - Sentiment Report Markdown Export & Print/PDF
 *  - KG Timeline Date Filter & Ego-Graph (1-2 hops) Isolation
 *
 * Wrapped in an IIFE to prevent any top-level lexical collisions with app.js / extensions.js.
 */

(function () {
  "use strict";

  const ws = {};
  let mcpCache = null;
  let ttsEnginesCatalog = null;
  let routerExCache = [];
  let p360Data = null;
  let p360ActiveTab = "profile";
  let kgRawEntities = [];
  let kgRawRelations = [];
  let kgSelectedEgoName = null;
  let chatInspectorOpen = false;
  let lastInspectedRow = null;

  const MCP_TOOL_SAMPLE_ARGS = {
    alfred_search_memory: '{"query": "przedszkole", "top_k": 8}',
    alfred_get_agenda: '{"days": 7}',
    alfred_get_person_360: '{"person": "przemek"}',
    alfred_kg_neighbors: '{"entity": "Romek", "depth": 1}',
    alfred_search_chats: '{"query": "", "limit": 10}',
    alfred_get_sentiment_summary: '{"days": 30, "category": "all"}',
    alfred_memory_stats: "{}",
    alfred_remember_fact: '{"content": "Przykładowy fakt testowy", "category": "fact"}',
    alfred_create_calendar_event: '{"title": "Wizyta u dentysty", "start": "2026-12-28T15:00", "calendar": "wspolny"}',
  };

  function _fmtDateShort(iso) {
    if (!iso) return "—";
    if (typeof iso === "string" && /^\d{4}-\d{2}-\d{2}$/.test(iso.trim()) && typeof window.fmtDateOnly === "function") {
      return window.fmtDateOnly(iso);
    }
    try {
      const d = new Date(iso);
      if (Number.isNaN(d.getTime())) return String(iso);
      const loc = typeof window.getAppLocale === "function" ? window.getAppLocale() : "pl-PL";
      return d.toLocaleString(loc, {
        day: "2-digit",
        month: "2-digit",
        year: "numeric",
        hour: "2-digit",
        minute: "2-digit",
      });
    } catch {
      return String(iso);
    }
  }

  function _copyText(text, okMsg = "Skopiowano do schowka") {
    if (!text) return;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(
        () => showToast(okMsg),
        () => showToast("Nie udało się skopiować — zaznacz tekst ręcznie", true)
      );
    } else {
      const ta = document.createElement("textarea");
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      try {
        document.execCommand("copy");
        showToast(okMsg);
      } catch {
        showToast("Nie udało się skopiować", true);
      }
      ta.remove();
    }
  }

  // =========================================================================
  // 1. PERSON 360° UNIFIED SLIDE-OVER DRAWER
  // =========================================================================

  function renderPerson360Body() {
    const body = $("#p360-body");
    if (!body) return;
    if (!p360Data || !p360Data.found) {
      body.innerHTML = `<div class="alert alert-warn">Nie znaleziono pełnych danych dla tej osoby.</div>`;
      return;
    }
    const p = p360Data.person || {};
    const tl = p360Data.timeline || [];
    const sent = p360Data.sentiment || {};
    const bio = p360Data.biometrics || {};
    const kg = p360Data.kg || {};

    if (p360ActiveTab === "profile") {
      const phones = (p.phone_numbers || []).map((x) => `<span class="pill pill-ok">📱 ${esc(x)}</span>`).join(" ") || '<span class="muted-note">brak</span>';
      const fbIds = [...(p.messenger_names || []), ...(p.messenger_ids || [])].map((x) => `<span class="pill pill-blue">FB: ${esc(x)}</span>`).join(" ") || '<span class="muted-note">brak</span>';
      const aliases = (p.aliases || []).map((x) => `<span class="pill pill-muted">${esc(x)}</span>`).join(" ") || '<span class="muted-note">brak</span>';
      const mc = p.message_counts || {};
      body.innerHTML = `
        <div class="subcard">
          <div class="dbg-pills">
            <span class="pill pill-ok">Relacja: ${esc(p.relation || "—")}</span>
            <span class="pill pill-blue">Dostęp głosowy: ${esc(p.voice_access || "none")}</span>
            <span class="pill pill-purple">Zwrot: ${esc(p.address_form || "—")} (${esc(p.grammatical_gender || "?")})</span>
            ${bio.enrolled ? `<span class="pill pill-ok">🧬 Wzorzec głosu (${bio.samples_count} prób.)</span>` : '<span class="pill pill-muted">⚪ Brak wzorca głosu</span>'}
          </div>
          ${p.notes ? `<div class="mt-8"><strong>Notatki:</strong> ${esc(p.notes)}</div>` : ""}
        </div>
        <div class="subcard mt-8">
          <strong>📱 Telefony / WhatsApp / Signal</strong>
          <div class="dbg-pills mt-4">${phones}</div>
          ${p.signal_id ? `<div class="muted-note mt-4">Signal ID: <code>${esc(p.signal_id)}</code></div>` : ""}
        </div>
        <div class="subcard mt-8">
          <strong>💙 Messenger i Aliasy</strong>
          <div class="dbg-pills mt-4">${fbIds}</div>
          <div class="dbg-pills mt-4">${aliases}</div>
        </div>
        <div class="subcard mt-8">
          <strong>💬 Aktywność w archiwum komunikatorów</strong>
          <div class="dbg-pills mt-4">
            <span class="pill pill-ok">Razem: ${mc.total || 0}</span>
            <span class="pill pill-muted">WhatsApp: ${mc.whatsapp || 0}</span>
            <span class="pill pill-muted">Messenger: ${mc.messenger || 0}</span>
            <span class="pill pill-muted">Signal: ${mc.signal || 0}</span>
          </div>
          <div class="btn-row mt-8">
            <button type="button" class="btn btn-secondary btn-xs" data-p360-action="memory">🧠 Przeglądaj wiadomości</button>
            <button type="button" class="btn btn-secondary btn-xs" data-p360-action="chat">💬 Testuj czat jako ${esc(p.display_name || p.person_id)}</button>
            <button type="button" class="btn btn-secondary btn-xs" data-p360-action="voice">🧬 Nagraj próbkę głosu</button>
          </div>
        </div>`;
    } else if (p360ActiveTab === "timeline") {
      if (!tl.length) {
        body.innerHTML = `<div class="muted-note">Brak wpisów na chronologicznej osi czasu (L1/L2/L3/czaty) dla tej osoby.</div>`;
        return;
      }
      body.innerHTML = `<div class="kv-list">${tl
        .map((it) => {
          const badge = it.kind === "l3" ? "pill-ok" : (it.kind === "l2" ? "pill-blue" : (it.kind === "message" ? "pill-purple" : "pill-muted"));
          return `<div class="subcard" style="padding:8px 10px">
            <div style="display:flex;justify-content:space-between;gap:8px;align-items:center;flex-wrap:wrap">
              <div><span class="pill ${badge}">${esc(String(it.kind || "").toUpperCase())}</span> ${it.scope ? scopePillHtml(it.scope) : ""} <strong>${esc(it.title || "")}</strong></div>
              <span class="muted-note" style="font-size:11px">${_fmtDateShort(it.ts)}</span>
            </div>
            <div class="mt-4" style="font-size:12.5px;white-space:pre-wrap">${esc(String(it.content || it.text || "").slice(0, 320))}</div>
          </div>`;
        })
        .join("")}</div>`;
    } else if (p360ActiveTab === "sentiment") {
      const sm = sent.summary || {};
      const desc = sent.descriptive || {};
      const threads = sent.recent_threads || [];
      const avg = Number(sm.avg_score || 0);
      const cls = avg >= 0.15 ? "pill-ok" : (avg <= -0.15 ? "pill-err" : "pill-blue");
      body.innerHTML = `
        <div class="subcard">
          <div class="dbg-pills">
            <span class="pill ${cls}">Średni sentyment (90d): <strong>${avg >= 0 ? "+" : ""}${avg.toFixed(2)}</strong></span>
            <span class="pill pill-muted">Wątków: ${sm.total_threads ?? threads.length}</span>
            <span class="pill pill-ok">👍 ${sm.positive_pct ?? 0}%</span>
            <span class="pill pill-err">👎 ${sm.negative_pct ?? 0}%</span>
          </div>
          ${desc.headline ? `<div class="mt-8"><strong>Podsumowanie:</strong> ${esc(desc.headline)}</div>` : ""}
          ${desc.narrative ? `<div class="muted-note mt-4" style="white-space:pre-wrap">${esc(desc.narrative)}</div>` : ""}
        </div>
        <div class="kv-list mt-8">
          ${threads.length
            ? threads
                .map((th) => {
                  const sc = Number(th.score || 0);
                  const pCls = sc >= 0.15 ? "pill-ok" : (sc <= -0.15 ? "pill-err" : "pill-muted");
                  return `<div class="subcard" style="padding:8px 10px">
                    <div style="display:flex;justify-content:space-between;gap:6px;flex-wrap:wrap">
                      <strong>${esc(th.chat_name || th.zone || th.source_label || "Wątek")}</strong>
                      <span class="pill ${pCls}">${esc(th.label || "neutral")} (${sc >= 0 ? "+" : ""}${sc.toFixed(2)})</span>
                    </div>
                    <div class="muted-note mt-4">${_fmtDateShort(th.last_ts || th.started_at)} • ${th.msg_count || 1} wyp.</div>
                    ${th.excerpt ? `<div class="mt-4" style="font-size:12px">${esc(String(th.excerpt).slice(0, 220))}</div>` : ""}
                  </div>`;
                })
                .join("")
            : '<div class="muted-note">Brak ocenionych wątków sentymentu z udziałem tej osoby w ostatnich 90 dniach.</div>'}
        </div>`;
    } else if (p360ActiveTab === "biometrics") {
      const samples = bio.samples || [];
      body.innerHTML = `
        <div class="subcard">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
            <div>
              <strong>Status wzorca CAM++_LM:</strong>
              ${bio.enrolled ? `<span class="pill pill-ok">ZAREJESTROWANY (${bio.samples_count} próbek)</span>` : '<span class="pill pill-warn">Brak wzorca</span>'}
            </div>
            <button type="button" class="btn btn-primary btn-xs" data-p360-action="voice">🎙️ Nagraj / Zarządzaj</button>
          </div>
          ${bio.updated_at ? `<div class="muted-note mt-4">Ostatnia aktualizacja: ${_fmtDateShort(bio.updated_at)}</div>` : ""}
        </div>
        <div class="kv-list mt-8">
          ${samples.length
            ? samples
                .map(
                  (s) => `<div class="subcard" style="padding:8px 10px">
                    <div style="display:flex;justify-content:space-between;gap:6px;align-items:center">
                      <span><strong>${esc(s.label || s.sample_id || "Próbka WAV")}</strong></span>
                      <span class="muted-note">${s.duration_s ? `${Number(s.duration_s).toFixed(1)} s` : ""} • ${_fmtDateShort(s.created_at)}</span>
                    </div>
                    ${s.sample_id ? `<audio controls preload="none" src="/api/audio/biometrics/sample/wav?person_id=${encodeURIComponent(p.person_id)}&sample_id=${encodeURIComponent(s.sample_id)}" style="width:100%;height:30px;margin-top:6px"></audio>` : ""}
                  </div>`
                )
                .join("")
            : '<div class="muted-note">Brak zapisanych próbek WAV dla tej osoby.</div>'}
        </div>`;
    } else if (p360ActiveTab === "kg") {
      const ent = kg.entity;
      const rels = kg.relations || [];
      const facts = kg.linked_facts || [];
      if (!ent) {
        body.innerHTML = `<div class="muted-note">Brak powiązanego węzła w Grafie Wiedzy (KG). Zapisz profil osoby z opcją synchronizacji KG lub otwórz <button type="button" class="btn btn-secondary btn-xs" data-p360-action="kg">🕸️ Graf Wiedzy</button>.</div>`;
        return;
      }
      body.innerHTML = `
        <div class="subcard">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
            <div><strong>🕸️ Węzeł KG: ${esc(ent.name)}</strong> <span class="pill pill-purple">${esc(ent.kind || "person")}</span></div>
            <button type="button" class="btn btn-primary btn-xs" data-p360-action="kg">🎯 Pokaż na grafie</button>
          </div>
        </div>
        <div class="subcard mt-8">
          <strong>🔗 Relacje 1-hop (${rels.length})</strong>
          <div class="kv-list mt-4">
            ${rels.length
              ? rels
                  .map(
                    (r) => `<div style="font-size:12.5px"><strong>${esc(r.subject_name || r.source)}</strong> <span class="pill pill-blue">${esc(r.predicate)}</span> <strong>${esc(r.object_name || r.target)}</strong></div>`
                  )
                  .join("")
              : '<div class="muted-note">Brak relacji w KG.</div>'}
          </div>
        </div>
        <div class="subcard mt-8">
          <strong>🧠 Powiązane fakty L3 (${facts.length})</strong>
          <div class="kv-list mt-4">
            ${facts.length
              ? facts
                  .map(
                    (f) => `<div style="font-size:12.5px;border-bottom:1px solid var(--border);padding-bottom:6px">
                      ${scopePillHtml(f.scope, f.flags)} <span class="pill pill-muted">${esc(f.category || "general")}</span>
                      <div class="mt-4">${esc(f.content)}</div>
                    </div>`
                  )
                  .join("")
              : '<div class="muted-note">Brak bezpośrednio powiązanych faktów L3.</div>'}
          </div>
        </div>`;
    }
  }

  ws.openPerson360 = async function openPerson360(personId, initialTab = "profile") {
    const bd = $("#person-360-backdrop");
    const body = $("#p360-body");
    if (!bd || !body) return;
    p360ActiveTab = initialTab || "profile";
    $$("#p360-tabs .subtab-btn").forEach((b) => b.classList.toggle("active", b.dataset.p360Tab === p360ActiveTab));
    $("#p360-title").textContent = `🪪 Karta 360°: ${personId}`;
    $("#p360-sub").textContent = "Ładowanie zunifikowanego profilu…";
    body.innerHTML = `<div class="muted-note">⏳ Pobieranie profilu, osi czasu, sentymentu, biometrii i Grafu Wiedzy…</div>`;
    bd.classList.remove("hidden");
    try {
      const data = await apiJson(`/api/persons/360?person_id=${encodeURIComponent(personId)}`);
      p360Data = data;
      const p = data.person || {};
      $("#p360-title").textContent = `🪪 ${p.display_name || personId}`;
      $("#p360-sub").textContent = `${p.person_id || personId} • ${p.relation || "kontakt"} • ${p.phone_number || "brak tel."}`;
      renderPerson360Body();
    } catch (err) {
      body.innerHTML = `<div class="alert alert-err">Błąd ładowania Karty 360°: ${esc(err.message)}</div>`;
    }
  };

  ws.closePerson360 = function closePerson360() {
    $("#person-360-backdrop")?.classList.add("hidden");
  };

  // =========================================================================
  // 2. ALFRED MEMORY MCP SERVER MANAGEMENT & LIVE TOOL TESTER
  // =========================================================================

  function renderMcpPanel(data) {
    if (!data) return;
    mcpCache = data;
    const pill = $("#mcp-status-pill");
    if (pill) {
      const en = !!data.enabled;
      const ro = !!data.read_only;
      const vlt = !!data.allow_vaults;
      pill.textContent = en
        ? `● AKTYWNY${ro ? " • RO" : " • RW"}${vlt ? " • ⚠️ SEJFY" : " • 🏠 HOUSEHOLD"}`
        : "○ WYŁĄCZONY";
      pill.className = `pill ${en ? (vlt ? "pill-warn" : "pill-ok") : "pill-muted"}`;
    }
    if ($("#mcp-endpoint-url")) $("#mcp-endpoint-url").textContent = data.endpoint_url || "https://172.23.0.7:8444/mcp";
    if ($("#mcp-token-display")) $("#mcp-token-display").value = data.token_masked || "***";
    if ($("#mcp-cfg-enabled")) $("#mcp-cfg-enabled").checked = !!data.enabled;
    if ($("#mcp-cfg-readonly")) $("#mcp-cfg-readonly").checked = !!data.read_only;
    const vChk = $("#mcp-cfg-vaults");
    if (vChk) {
      vChk.checked = !!data.allow_vaults;
      vChk.disabled = !data.debug_mode && !data.allow_vaults;
    }
    const snips = data.snippets || {};
    if ($("#mcp-snippet-json")) $("#mcp-snippet-json").textContent = snips.antigravity_or_cursor_json || "";
    if ($("#mcp-snippet-stdio")) $("#mcp-snippet-stdio").textContent = snips.stdio_cmd || "";

    const tools = data.tools || [];
    if ($("#mcp-tools-cnt")) $("#mcp-tools-cnt").textContent = `${tools.length} narzędzi • ${(data.resources || []).length} zasobów`;
    const sel = $("#mcp-test-tool");
    if (sel && tools.length) {
      const prev = sel.value;
      sel.innerHTML = tools
        .map((t) => `<option value="${esc(t.name)}">${esc(t.name)} — ${esc(String(t.description || "").slice(0, 68))}</option>`)
        .join("");
      if (prev && tools.some((t) => t.name === prev)) sel.value = prev;
      else sel.value = "alfred_memory_stats";
      if ($("#mcp-test-args") && (!$("#mcp-test-args").value.trim() || $("#mcp-test-args").value === "{}")) {
        $("#mcp-test-args").value = MCP_TOOL_SAMPLE_ARGS[sel.value] || "{}";
      }
    }

    const auditBox = $("#mcp-audit-list");
    if (auditBox) {
      const logs = data.recent_calls || [];
      auditBox.innerHTML = logs.length
        ? logs
            .slice(0, 20)
            .map(
              (c) => `<div class="kv-row" style="font-size:12px">
                <span><code>${esc(c.method || "?")}</code> ${c.target ? `<strong>${esc(c.target)}</strong>` : ""} <span class="muted-note">(${esc(c.client || "mcp")})</span></span>
                <span><span class="pill ${c.ok ? "pill-ok" : "pill-err"}">${c.ok ? "OK" : "ERR"}</span> <span class="muted-note">${c.elapsed_ms ?? 0} ms • ${_fmtDateShort(c.ts)}</span></span>
              </div>`
            )
            .join("")
        : '<div class="muted-note">Brak wywołań MCP od startu serwera — przetestuj narzędzie powyżej!</div>';
    }
  }

  ws.loadMcpPanel = async function loadMcpPanel() {
    if (!$("#mcp-status-pill")) return;
    try {
      const data = await apiJson("/api/mcp/status");
      renderMcpPanel(data);
    } catch (err) {
      if ($("#mcp-status-pill")) $("#mcp-status-pill").textContent = `Błąd: ${err.message}`;
    }
  };

  async function saveMcpConfig({ rotateToken = false } = {}) {
    const body = {
      enabled: !!$("#mcp-cfg-enabled")?.checked,
      read_only: !!$("#mcp-cfg-readonly")?.checked,
      allow_vaults: !!$("#mcp-cfg-vaults")?.checked,
      rotate_token: !!rotateToken,
    };
    const res = await apiJson("/api/mcp/config", {
      method: "POST",
      body: JSON.stringify(body),
    });
    renderMcpPanel(res);
    showToast(rotateToken ? "🔄 Wygenerowano nowy token Bearer MCP" : "💾 Zapisano ustawienia serwera MCP");
  }

  async function runMcpToolTest() {
    const toolName = $("#mcp-test-tool")?.value || "alfred_memory_stats";
    const rawArgs = ($("#mcp-test-args")?.value || "{}").trim() || "{}";
    let parsedArgs = {};
    try {
      parsedArgs = JSON.parse(rawArgs);
    } catch (e) {
      showToast(`Niepoprawny JSON argumentów: ${e.message}`, true);
      return;
    }
    const out = $("#mcp-test-output");
    if (out) {
      out.classList.remove("hidden");
      out.textContent = `⏳ Wywołuję MCP tool: ${toolName}…`;
    }
    const btn = $("#btn-mcp-test-run");
    if (btn) btn.disabled = true;
    try {
      const res = await apiJson("/api/mcp/test", {
        method: "POST",
        body: JSON.stringify({ name: toolName, arguments: parsedArgs }),
      });
      if (out) out.textContent = JSON.stringify(res, null, 2);
      await ws.loadMcpPanel();
    } catch (err) {
      if (out) out.textContent = `BŁĄD: ${err.message}`;
      showToast(err.message, true);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  // =========================================================================
  // 3. A/B TTS SYNTHESIZER COMPARATOR
  // =========================================================================

  async function ensureTtsCatalogForAb() {
    if (ttsEnginesCatalog) return ttsEnginesCatalog;
    try {
      const cfg = await apiJson("/api/audio/tts/config");
      ttsEnginesCatalog = cfg.engines || {};
    } catch {
      ttsEnginesCatalog = {};
    }
    return ttsEnginesCatalog;
  }

  function populateAbVoiceSelect(engineSelId, voiceSelId) {
    const eng = $(engineSelId)?.value || "wilga";
    const vSel = $(voiceSelId);
    if (!vSel) return;
    const cat = (ttsEnginesCatalog || {})[eng];
    const voices = (cat && Array.isArray(cat.voices)) ? cat.voices : [];
    const prev = vSel.value;
    if (voices.length) {
      vSel.innerHTML = voices
        .map((v) => {
          const id = typeof v === "string" ? v : (v.id || v.name || "");
          const lbl = typeof v === "string" ? v : (v.label || v.name || id);
          return `<option value="${esc(id)}">${esc(lbl)}</option>`;
        })
        .join("");
      if (prev && voices.some((v) => (typeof v === "string" ? v : v.id) === prev)) {
        vSel.value = prev;
      } else if (cat.default_voice) {
        vSel.value = cat.default_voice;
      }
    } else {
      const defaults = {
        wilga: [["kuba", "kuba (Wilga)"], ["ewa", "ewa (Wilga)"]],
        piper: [["pl_PL-darkman-medium", "darkman-medium"], ["pl_PL-gosia-medium", "gosia-medium"]],
        pokka: [["default", "default (Pokka)"]],
        "supertonic-3": [["M1", "M1 (męski)"], ["F1", "F1 (żeński)"]],
      }[eng] || [["", "domyślny"]];
      vSel.innerHTML = defaults.map(([id, lbl]) => `<option value="${esc(id)}">${esc(lbl)}</option>`).join("");
    }
  }

  async function initTtsAbSelectors() {
    if (!$("#tts-ab-a-engine")) return;
    await ensureTtsCatalogForAb();
    populateAbVoiceSelect("#tts-ab-a-engine", "#tts-ab-a-voice");
    populateAbVoiceSelect("#tts-ab-b-engine", "#tts-ab-b-voice");
  }

  async function runTtsAbCompare() {
    const btn = $("#btn-tts-ab-run");
    const outA = $("#tts-ab-a-out");
    const outB = $("#tts-ab-b-out");
    const text = ($("#tts-ab-text")?.value || "").trim();
    if (!text) {
      showToast("Wpisz zdanie testowe", true);
      return;
    }
    if (btn) btn.disabled = true;
    if (outA) outA.innerHTML = '<div class="muted-note">⏳ Syntetyzuję Wariant A…</div>';
    if (outB) outB.innerHTML = '<div class="muted-note">⏳ Syntetyzuję Wariant B…</div>';
    try {
      const res = await apiJson("/api/audio/tts/compare", {
        method: "POST",
        body: JSON.stringify({
          text,
          a: {
            engine: $("#tts-ab-a-engine")?.value || "wilga",
            voice: $("#tts-ab-a-voice")?.value || "",
            speed: Number($("#tts-ab-a-speed")?.value || 1.15),
          },
          b: {
            engine: $("#tts-ab-b-engine")?.value || "piper",
            voice: $("#tts-ab-b-voice")?.value || "",
            speed: Number($("#tts-ab-b-speed")?.value || 1.0),
          },
        }),
      });
      const renderSide = (item, other) => {
        if (!item) return '<div class="alert alert-err">Brak wyniku</div>';
        if (item.error) return `<div class="alert alert-err">${esc(item.error)}</div>`;
        const faster = other && !other.error && Number(item.latency_ms) < Number(other.latency_ms);
        return `
          <div class="dbg-pills">
            <span class="pill ${faster ? "pill-ok" : "pill-blue"}">⚡ ${esc(item.latency_ms)} ms${faster ? " (szybszy!)" : ""}</span>
            <span class="pill pill-muted">⏱️ Audio: ${esc(item.duration_ms)} ms</span>
            <span class="pill pill-muted">${esc(item.engine)}:${esc(item.voice)} • ${Number(item.speed || 1).toFixed(2)}×</span>
          </div>
          <audio controls src="data:audio/wav;base64,${item.audio_b64}" style="width:100%;height:34px;margin-top:8px"></audio>`;
      };
      if (outA) outA.innerHTML = renderSide(res.a, res.b);
      if (outB) outB.innerHTML = renderSide(res.b, res.a);
    } catch (err) {
      const errHtml = `<div class="alert alert-err">${esc(err.message)}</div>`;
      if (outA) outA.innerHTML = errHtml;
      if (outB) outB.innerHTML = errHtml;
      showToast(err.message, true);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  // =========================================================================
  // 4. ROUTER E5 TRAINING EXAMPLES EDITOR
  // =========================================================================

  function renderRouterExamples(data) {
    const tbody = $("#router-ex-tbody");
    const pill = $("#router-ex-total-pill");
    if (!tbody) return;
    const items = data.items || [];
    routerExCache = items;
    if (pill) {
      const byL = Object.entries(data.by_label || {})
        .map(([k, v]) => `${k}: ${v}`)
        .join(" • ");
      pill.textContent = `${data.total ?? items.length} przykładów${byL ? ` (${byL})` : ""}`;
    }
    tbody.innerHTML = items.length
      ? items
          .map(
            (r) => `<tr>
              <td><code>#${r.id}</code></td>
              <td style="max-width:360px">${esc(r.query_text)}</td>
              <td><span class="pill ${String(r.label).startsWith("GEMINI") ? "pill-purple" : "pill-ok"}">${esc(r.label)}</span></td>
              <td class="muted-note">${esc(r.source || "—")}</td>
              <td class="muted-note">${_fmtDateShort(r.created_at)}</td>
              <td><button type="button" class="btn btn-danger btn-xs" data-del-router-ex="${r.id}" title="Usuń przykład i przeładuj klasyfikator E5">🗑️ Usuń</button></td>
            </tr>`
          )
          .join("")
      : '<tr><td colspan="6" class="muted-note">Brak zapisanych przykładów uczących dla tego filtra.</td></tr>';
  }

  ws.loadRouterExamples = async function loadRouterExamples() {
    if (!$("#router-ex-tbody")) return;
    const q = ($("#router-ex-q")?.value || "").trim();
    const label = ($("#router-ex-label")?.value || "").trim();
    try {
      const data = await apiJson(`/api/router/examples?q=${encodeURIComponent(q)}&label=${encodeURIComponent(label)}&limit=150`);
      renderRouterExamples(data);
    } catch (err) {
      $("#router-ex-tbody").innerHTML = `<tr><td colspan="6" class="alert alert-err">${esc(err.message)}</td></tr>`;
    }
  };

  // =========================================================================
  // 5. QUEUE, CRON SCHEDULE, LIVE MODEL SLOTS & ADMIN JOBS TELEMETRY
  // =========================================================================

  let _adminJobsLiveTimer = null;
  let _adminJobsLivePaused = false;
  let _adminJobsPollInFlight = false;
  let _adminJobsLastPayload = null;
  let _adminJobsLastSig = "";

  function _renderPriorityBanner(prio) {
    const banner = $("#schedule-priority-banner");
    if (!banner || !prio) return;
    const critOn = !!prio.critical_active;
    const drmOn = !!prio.dreaming_active;
    const sentPre = !!(prio.preempted ?? prio.sentiment_preempted);
    const critLbl = Array.isArray(prio.critical_labels) && prio.critical_labels.length ? prio.critical_labels.join(", ") : "Aktywna";
    const drmLbl = Array.isArray(prio.dreaming_labels) && prio.dreaming_labels.length ? prio.dreaming_labels.join(", ") : "Aktywny";
    banner.innerHTML = [
      `<span class="pill ${critOn ? "pill-warn" : "pill-ok"}">🔴 P0 Krytyczna (Głos/Czat): <strong>${critOn ? esc(critLbl) : "Wolna"}</strong></span>`,
      `<span class="pill ${drmOn ? "pill-blue" : "pill-muted"}">🟣 P1 Dreaming (L1→L2→L3): <strong>${drmOn ? esc(drmLbl) : "Bezczynny"}</strong></span>`,
      `<span class="pill ${sentPre ? "pill-warn" : "pill-ok"}">🟢 P2 Sentyment: <strong>${sentPre ? `Wstrzymany (${esc(prio.reason || "priorytet")})` : "Gotowy"}</strong></span>`,
      `<span class="pill pill-muted">Sloty blokujące: ${Array.isArray(prio.blocking_slots) ? prio.blocking_slots.length : 0}</span>`,
    ].join("");
  }

  let _appliedJobsHistFilter = "all";
  let _appliedJobsHistModel = "all";

  ws.renderAdminJobsDashboard = function renderAdminJobsDashboard(aj) {
    if (!aj) return;
    _adminJobsLastPayload = aj;
    const stF = _appliedJobsHistFilter;
    const mF = _appliedJobsHistModel;
    const sig = JSON.stringify([stF, mF, aj.count, aj.items, aj.models, aj.priority, (aj.recent || []).slice(0, 40)]);
    if (sig === _adminJobsLastSig) return;
    _adminJobsLastSig = sig;
    const ext = window.AlfredExt || {};
    const fmtElapsed = ext._jobsFmtElapsed || ((s) => `${Number(s || 0).toFixed(1)} s`);
    const fmtRate = ext._jobsFmtRate || ((r, u) => (r ? `${Number(r).toFixed(2)} ${u || "elem."}/s` : ""));
    const fmtEta = ext._jobsFmtEta || ((s) => (s ? `ETA ~${Math.round(s)} s` : ""));
    const modelBadge = ext._jobsModelBadge || ((m) => `<span class="pill pill-muted">${esc(m || "System")}</span>`);
    const srcTag = ext._jobsSrcTag || ((s) => `<span class="pill pill-muted">${esc(s || "system")}</span>`);

    if (aj.priority && Object.keys(aj.priority).length) {
      _renderPriorityBanner(aj.priority);
    }

    // 1. Visual Model Slots Grid
    const slotsGrid = $("#admin-models-slots-grid");
    if (slotsGrid && typeof ext._renderModelSlotsVisual === "function") {
      const html = ext._renderModelSlotsVisual(aj.models || [], { compact: false });
      slotsGrid.innerHTML = html || '<div class="muted-note">Brak danych o slotach modeli.</div>';
    }

    // 2. Active Running Jobs with rich progress, speed & ETA
    const running = Array.isArray(aj.items) ? aj.items : [];
    const cntPill = $("#admin-active-jobs-count");
    if (cntPill) {
      cntPill.textContent = `${running.length} aktywnych`;
      cntPill.className = running.length > 0 ? "pill pill-blue jobs-pill-busy" : "pill pill-muted";
    }
    const activeBox = $("#admin-active-jobs-live");
    if (activeBox) {
      if (!running.length) {
        activeBox.innerHTML = '<div class="muted-note">✅ Brak trwających zadań w tle — wszystkie potoki i kolejki są bezczynne.</div>';
      } else {
        activeBox.innerHTML = running
          .map((j) => {
            const pct = j.progress_pct != null ? Math.min(100, Math.max(0, Number(j.progress_pct))) : null;
            const isPaused = j.status === "paused";
            const isCancelling = !!(j.cancel_requested || j.status === "cancelling");
            const progTxt =
              pct != null
                ? `${pct.toFixed(1)}%${j.done != null ? ` (${j.done}/${j.total} ${j.unit || ""})` : ""}`
                : j.done != null
                ? `${j.done}${j.total ? ` / ${j.total}` : ""} ${j.unit || ""}`.trim()
                : "w toku…";
            const rateTxt = j.extra_rate_label || fmtRate(j.rate_per_sec, j.unit) || "—";
            const etaTxt = fmtEta(j.eta_s) || (pct != null && pct >= 99 ? "kończenie…" : "—");
            const elTxt = j.elapsed_s != null ? fmtElapsed(j.elapsed_s) : "—";
            const stBadge = isCancelling
              ? '<span class="pill pill-warn">⏹️ Zatrzymywanie…</span>'
              : isPaused
              ? '<span class="pill pill-warn">⏸️ Wstrzymane (priorytet)</span>'
              : '<span class="pill pill-blue">⚡ Przetwarza</span>';
            const stopBtnHtml = j.cancellable === false
              ? ""
              : `<button type="button" class="btn btn-danger btn-xs" data-job-cancel-id="${esc(j.id)}" data-job-cancel-kind="${esc(j.kind || "")}" ${isCancelling ? "disabled" : ""} title="Zatrzymaj / anuluj to zadanie w tle">${isCancelling ? "⏹️ Zatrzymywanie…" : "⏹ Zatrzymaj"}</button>`;
            return `<div class="admin-job-card ${isPaused || isCancelling ? "is-paused" : ""}">
              <div class="admin-job-head">
                <div style="min-width:0;flex:1">
                  <div class="jobs-item-title">
                    <strong>${esc(j.label)}</strong>
                    ${modelBadge(j.model, j.model_key)}
                    ${srcTag(j.source)}
                    ${j.stage ? `<span class="pill pill-muted">${esc(j.stage)}</span>` : ""}
                  </div>
                  <div class="muted-note mt-4">${esc(j.raw_detail || j.detail || "")}</div>
                </div>
                <div class="btn-row">
                  ${stBadge}
                  ${stopBtnHtml}
                  <button type="button" class="btn btn-secondary btn-xs" data-job-jump-tab="${esc(j.tab || "system")}" data-job-jump-subtab="${esc(j.subtab || "jobs")}">Otwórz →</button>
                </div>
              </div>
              <div class="job-prog-track" style="height:8px">
                <div class="job-prog-fill ${isPaused || isCancelling ? "is-warn" : ""} ${pct == null ? "is-indeterminate" : ""}" style="width:${pct != null ? Math.max(3, pct) : 38}%"></div>
              </div>
              <div class="admin-job-stats">
                <div><div class="admin-job-stat-lbl">Postęp</div><div class="admin-job-stat-val">${esc(progTxt)}</div></div>
                <div><div class="admin-job-stat-lbl">Szybkość</div><div class="admin-job-stat-val">${esc(rateTxt)}</div></div>
                <div><div class="admin-job-stat-lbl">Czas trwania</div><div class="admin-job-stat-val">${esc(elTxt)}</div></div>
                <div><div class="admin-job-stat-lbl">Szac. pozostało</div><div class="admin-job-stat-val">${esc(etaTxt)}</div></div>
              </div>
            </div>`;
          })
          .join("");
      }
    }

    // 3. Full persistent 24h completed history (NEVER affected by modal clearing!)
    const histTbody = $("#admin-recent-jobs-tbody");
    if (histTbody) {
      const recentAll = Array.isArray(aj.recent) ? aj.recent : [];
      const stFilter = _appliedJobsHistFilter;
      const mFilter = _appliedJobsHistModel;
      const rows = recentAll.filter((r) => {
        const mf = window.AlfredListKit?.matchesMultiFilter;
        if (stFilter !== "all" && (mf ? !mf(r.status || "done", stFilter) : String(r.status || "done") !== stFilter)) return false;
        if (mFilter !== "all" && (mf ? !mf(r.model_key || "cpu", mFilter) : String(r.model_key || "cpu") !== mFilter)) return false;
        return true;
      });
      if (!rows.length) {
        histTbody.innerHTML = `<tr><td colspan="7" class="muted-note">${recentAll.length ? "Brak wpisów pasujących do filtra." : "Brak zapisanych wykonanych zadań w ostatnich 24 h."}</td></tr>`;
      } else {
        histTbody.innerHTML = rows
          .map((r) => {
            const st = String(r.status || "done");
            const isErr = st === "error";
            const isCanc = st === "cancelled" || st === "preempted";
            const stPill = isErr
              ? '<span class="pill pill-err">❌ Błąd</span>'
              : st === "preempted"
              ? '<span class="pill pill-warn">🛡️ Ustąpiło</span>'
              : isCanc
              ? '<span class="pill pill-warn">⏹️ Anulowano</span>'
              : '<span class="pill pill-ok">✅ Gotowe</span>';
            const cntTxt = r.done != null ? `${r.done}${r.total ? `/${r.total}` : ""} ${r.unit || ""}`.trim() : "";
            const rateTxt = fmtRate(r.rate_per_sec, r.unit);
            const perfHtml = [cntTxt ? `<strong>${esc(cntTxt)}</strong>` : "", rateTxt ? `<span class="muted-note">⚡ ${esc(rateTxt)}</span>` : ""]
              .filter(Boolean)
              .join("<br/>") || '<span class="muted-note">—</span>';
            return `<tr>
              <td class="muted-note" style="white-space:nowrap">${_fmtDateShort(r.finished_at)}</td>
              <td>
                <div><strong>${esc(r.label)}</strong></div>
                <div class="muted-note" style="font-size:11px;max-width:380px;word-break:break-word">${esc(r.detail || "")}</div>
              </td>
              <td>${modelBadge(r.model, r.model_key)}</td>
              <td>${srcTag(r.source)}</td>
              <td>${perfHtml}</td>
              <td style="white-space:nowrap">${r.elapsed_s != null ? esc(fmtElapsed(r.elapsed_s)) : "—"}</td>
              <td>${stPill}</td>
            </tr>`;
          })
          .join("");
      }
    }
  };

  async function _pollAdminJobsLiveOnce({ forceSlots = false } = {}) {
    if (_adminJobsPollInFlight) return;
    _adminJobsPollInFlight = true;
    try {
      const qs = forceSlots ? "?recent_limit=40&force_slots=1" : "?recent_limit=40";
      const aj = await apiJson(`/api/jobs/active${qs}`, { noDedup: true });
      ws.renderAdminJobsDashboard(aj);
      window.AlfredExt?.renderJobsTray?.(aj);
    } catch {
    } finally {
      _adminJobsPollInFlight = false;
    }
  }

  function _updateAdminLivePill() {
    const pill = $("#admin-jobs-live-pill");
    const btn = $("#btn-admin-jobs-live-toggle");
    if (pill) {
      pill.textContent = _adminJobsLivePaused ? "⏸️ Live wstrzymany" : "🟢 Live co 2,5 s";
      pill.className = _adminJobsLivePaused ? "pill pill-muted" : "pill pill-ok";
    }
    if (btn) {
      btn.textContent = _adminJobsLivePaused ? "▶ Wznów Live" : "⏸️ Pauza";
    }
  }

  ws.isAdminJobsPaused = function isAdminJobsPaused() {
    return !!_adminJobsLivePaused;
  };

  ws.stopScheduleLivePolling = function stopScheduleLivePolling() {
    if (_adminJobsLiveTimer) {
      clearInterval(_adminJobsLiveTimer);
      _adminJobsLiveTimer = null;
    }
  };

  ws.syncScheduleLivePolling = function syncScheduleLivePolling(tab, sub) {
    const onJobsView = tab === "system" && sub === "jobs";
    ws.stopScheduleLivePolling();
    _updateAdminLivePill();
    // Single unified poller lives in app.js (syncJobsFastPolling) — zero duplicate /api/jobs/active requests!
    if (typeof syncJobsFastPolling === "function") {
      syncJobsFastPolling(onJobsView && !_adminJobsLivePaused ? 1 : Number(window.AlfredExt?._lastActiveJobs?.count || 0));
    }
  };

  ws.loadSchedulePanel = async function loadSchedulePanel() {
    const tbody = $("#schedule-tbody");
    if (!tbody) return;
    ws.syncScheduleLivePolling("system", "jobs");
    try {
      const data = await apiJson("/api/system/schedule");
      _renderPriorityBanner(data.priority || {});

      const scheds = data.schedules || [];
      tbody.innerHTML = scheds
        .map((s) => {
          const lr = s.last_run;
          const lastHtml = lr
            ? `<span class="pill ${lr.status === "ok" || lr.status === "completed" ? "pill-ok" : "pill-warn"}">${esc(lr.status || "?")}</span> <span class="muted-note">${_fmtDateShort(lr.finished_at || lr.started_at)}</span>`
            : '<span class="muted-note">—</span>';
          const runningBadge = s.running
            ? ' <span class="pill pill-blue jobs-pill-busy" title="Poprzednie uruchomienie w toku — nowe tego samego typu nie wystartuje">⏳ W toku</span>'
            : "";
          const actHtml = s.trigger_id
            ? `<button type="button" class="btn btn-secondary btn-xs" data-sched-trigger="${esc(s.trigger_id)}" ${s.running ? 'disabled title="Poprzednie uruchomienie tego typu zadania jeszcze trwa"' : ""}>${s.running ? "⏳ W toku…" : "▶ Uruchom teraz"}</button>`
            : '<span class="muted-note">auto</span>';
          return `<tr>
            <td><strong>${esc(s.name)}</strong> ${s.enabled ? "" : '<span class="pill pill-muted">WYŁ.</span>'}${runningBadge}</td>
            <td><code>${esc(s.cron)}</code></td>
            <td><span class="pill pill-muted">${esc(s.priority)}</span><div class="muted-note mt-4">${esc(s.model)}</div></td>
            <td>${s.next_run ? _fmtDateShort(s.next_run) : '<span class="muted-note">wyłączone</span>'}</td>
            <td>${lastHtml}</td>
            <td>${actHtml}</td>
          </tr>`;
        })
        .join("");

      ws.renderAdminJobsDashboard(data.active_jobs || {});
      window.AlfredExt?.renderJobsTray?.(data.active_jobs || {});
    } catch (err) {
      tbody.innerHTML = `<tr><td colspan="6" class="alert alert-err">${esc(err.message)}</td></tr>`;
    }
  };

  // =========================================================================
  // 5b. ASYNCHRONOUS DOMAIN AGENTS, EVENT BUS & PROACTIVE GATEKEEPER
  // =========================================================================

  ws.renderAgentProposalsList = function renderAgentProposalsList() {
    const pBox = $("#agent-proposals-list");
    if (!pBox) return;
    const all = Array.isArray(ws._agentProposalsCache) ? ws._agentProposalsCache : [];
    const agF = $("#agent-prop-filter-agent")?.value || "";
    const kF = $("#agent-prop-filter-kind")?.value || "";
    const scF = $("#agent-prop-filter-scope")?.value || "";
    const filtered = all.filter((p) => {
      const mf = window.AlfredListKit?.matchesMultiFilter;
      if (agF && (mf ? !mf(p.agent_name || "", agF) : String(p.agent_name || "") !== agF)) return false;
      if (kF && (mf ? !mf(p.kind || "", kF) : String(p.kind || "") !== kF)) return false;
      if (scF) {
        const sc = String(p.scope || "HOUSEHOLD");
        const okSc = mf
          ? mf(sc, scF, { test: (val, tok) => (tok === "PRIVATE" ? val.startsWith("PRIVATE:") : val === tok) })
          : (scF === "PRIVATE" ? sc.startsWith("PRIVATE:") : sc === scF);
        if (!okSc) return false;
      }
      return true;
    });
    if ($("#agent-proposals-count")) {
      const isFilt = Boolean(agF || kF || scF);
      $("#agent-proposals-count").textContent = isFilt
        ? `${filtered.length} / ${all.length} oczekujących`
        : `${all.length} oczekujących`;
    }
    if (!all.length) {
      pBox.innerHTML = '<div class="muted-note">✅ Brak oczekujących propozycji agentów — wszystko obsłużone.</div>';
      return;
    }
    if (!filtered.length) {
      pBox.innerHTML = '<div class="muted-note">Brak propozycji spełniających wybrane filtry.</div>';
      return;
    }
    pBox.innerHTML = filtered
      .map(
        (p) => `<div class="home-att-row" data-proposal-id="${p.proposal_id}" data-agent-name="${esc(p.agent_name)}" data-kind="${esc(p.kind)}" data-cal-date="${esc(p.created_at || "")}" style="align-items:flex-start;gap:10px">
          <div style="flex:1;min-width:200px">
            <div class="dbg-pills" style="margin-bottom:4px">
              <span class="pill pill-purple">${esc(p.agent_name)}</span>
              <span class="pill pill-blue">${esc(p.kind)}</span>
              ${scopePillHtml(p.scope)}
              ${p.created_at ? `<span class="pill pill-muted" style="font-size:10.5px">🕒 ${_fmtDateShort(p.created_at)}</span>` : ""}
            </div>
            <div><strong>${esc(p.title)}</strong></div>
            ${p.detail ? `<div class="muted-note mt-4" style="font-size:11.8px">${esc(p.detail)}</div>` : ""}
          </div>
          <div class="btn-row" style="flex-shrink:0">
            <button type="button" class="btn btn-primary btn-xs" data-proposal-resolve="${p.proposal_id}" data-proposal-act="accept">✓ Zatwierdź</button>
            <button type="button" class="btn btn-secondary btn-xs" data-proposal-resolve="${p.proposal_id}" data-proposal-act="dismiss">✖ Odrzuć</button>
          </div>
        </div>`
      )
      .join("");
  };

  ws.loadDomainAgentsPanel = async function loadDomainAgentsPanel() {
    const grid = $("#domain-agents-grid");
    if (!grid) return;
    try {
      const data = await apiJson("/api/agents/overview");
      const agents = data.agents || [];
      const props = data.proposals || [];
      const events = data.events || [];
      const runs = data.runs || [];

      const activeCnt = agents.filter((a) => a.enabled).length;
      if ($("#domain-agents-summary-pill")) {
        $("#domain-agents-summary-pill").textContent = `${activeCnt}/${agents.length} aktywnych • ${props.length} propozycji`;
      }
      if ($("#agent-proposals-count")) {
        $("#agent-proposals-count").textContent = `${props.length} oczekujących`;
      }

      grid.innerHTML = agents
        .map((a) => {
          const stCls = !a.enabled
            ? "pill-muted"
            : a.last_status === "error"
            ? "pill-err"
            : a.last_status === "preempted"
            ? "pill-warn"
            : "pill-ok";
          const stTxt = !a.enabled
            ? "⏸️ Wstrzymany"
            : a.last_status === "error"
            ? "🔴 Błąd"
            : a.last_status === "preempted"
            ? "⏳ Ustąpił P0"
            : a.last_run_at
            ? "🟢 Gotowy"
            : "🆕 Nowy";
          const prioCls = a.priority <= 1 ? "pill-blue" : a.priority === 2 ? "pill-purple" : "pill-muted";
          const subs = (a.subscribes || []).length
            ? `<div class="muted-note mt-4" style="font-size:11px">Subskrybuje: ${a.subscribes.map((s) => `<code>${esc(s)}</code>`).join(", ")}</div>`
            : "";
          const sks = (a.skills || []).length
            ? `<div class="dbg-pills mt-4" title="prompts/skills/${esc(a.agent_name)}/">${a.skills
                .map((sk) => `<span class="pill pill-muted" style="font-size:10.5px">🧩 ${esc(sk)}</span>`)
                .join("")}</div>`
            : "";
          const ivOpts = [15, 30, 60, 120, 360]
            .map((m) => `<option value="${m}" ${Number(a.interval_minutes) === m ? "selected" : ""}>co ${m} min</option>`)
            .join("");
          return `<div class="subcard" style="display:flex;flex-direction:column;gap:6px">
            <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:6px;flex-wrap:wrap">
              <div>
                <strong>${esc(a.icon || "🤖")} ${esc(a.display_name)}</strong>
                <div class="dbg-pills mt-4">
                  <span class="pill ${prioCls}">${esc(a.priority_label || "P2")}</span>
                  <span class="pill pill-muted">${esc(a.uses_llm || "CPU")}</span>
                </div>
              </div>
              <span class="pill ${stCls}">${stTxt}</span>
            </div>
            <div class="muted-note" style="font-size:11.8px;line-height:1.4">${esc(a.description || "")}</div>
            ${subs}
            ${sks}
            ${a.last_summary ? `<div style="font-size:11.8px;padding:6px 8px;border-radius:6px;background:rgba(15,23,42,.5);border:1px solid var(--border)">${esc(a.last_summary)}</div>` : ""}
            ${a.last_error ? `<div class="alert alert-err" style="padding:5px 8px;font-size:11px;margin:0">${esc(a.last_error)}</div>` : ""}
            <div class="muted-note" style="font-size:11px">
              Biegi: <strong>${a.runs_count || 0}</strong> • Zdarzenia: <strong>${a.events_handled || 0}</strong> • LLM: <strong>${a.llm_calls_count || 0}</strong>
              ${a.last_run_at ? ` • Ost.: ${_fmtDateShort(a.last_run_at)}` : ""}
            </div>
            <div class="btn-row mt-4" style="flex-wrap:wrap;align-items:center">
              <button type="button" class="btn btn-primary btn-xs" data-agent-run="${esc(a.agent_name)}">▶ Uruchom</button>
              <button type="button" class="btn btn-secondary btn-xs" data-agent-toggle="${esc(a.agent_name)}" data-agent-next="${a.enabled ? "0" : "1"}">${a.enabled ? "⏸️ Wstrzymaj" : "▶ Włącz"}</button>
              <select class="select-sm" style="width:auto;font-size:11.5px" data-agent-interval="${esc(a.agent_name)}">${ivOpts}</select>
            </div>
          </div>`;
        })
        .join("");

      const wfBox = $("#agent-cross-workflows-box");
      if (wfBox) {
        const wfs = data.cross_agent_workflows || [];
        const cSkills = data.concierge_skills || [];
        const wfCards = wfs
          .map((w) => {
            const isAct = w.status === "active";
            const badge = isAct
              ? '<span class="pill pill-warn">⚡ Aktywna teraz</span>'
              : '<span class="pill pill-ok">🛡️ Uzbrojona</span>';
            return `<div class="subcard" style="padding:8px 10px">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap">
                <span class="muted-note" style="font-size:11px;font-weight:600">${esc(w.flow || "")}</span>
                ${badge}
              </div>
              <div style="font-size:12.5px;font-weight:600;margin-top:4px">${esc(w.title || "")}</div>
              <div class="muted-note mt-4" style="font-size:11.5px;line-height:1.38">${esc(w.detail || "")}</div>
            </div>`;
          })
          .join("");
        const conciergeRow = cSkills.length
          ? `<div class="subcard mt-8" style="padding:8px 10px;display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
              <div>
                <strong>🎙️ Concierge — szybka ścieżka live (&lt; 2 s, Voice / Signal / Admin Chat)</strong>
                <div class="muted-note" style="font-size:11.5px">Korzysta ze stanu wszystkich agentów przez Redis + MCP bez opóźniania odpowiedzi głosowej.</div>
              </div>
              <div class="dbg-pills" title="prompts/skills/concierge/">${cSkills
                .map((sk) => `<span class="pill pill-blue" style="font-size:10.5px">🧩 ${esc(sk)}</span>`)
                .join("")}</div>
            </div>`
          : "";
        wfBox.innerHTML = wfs.length
          ? `<div class="dbg-sec-title" style="margin-bottom:8px">🔀 Złożone procesy między-agentowe (${wfs.length})</div>
             <div class="grid-3" style="gap:8px">${wfCards}</div>${conciergeRow}`
          : conciergeRow;
      }

      ws._agentProposalsCache = props;
      const agSel = $("#agent-prop-filter-agent");
      if (agSel) {
        const prevAg = agSel.value || "";
        const agNames = Array.from(new Set(props.map((p) => String(p.agent_name || "")).filter(Boolean))).sort();
        agSel.innerHTML =
          '<option value="">🤖 Wszyscy agenci</option>' +
          agNames.map((n) => `<option value="${esc(n)}">${esc(n)}</option>`).join("");
        if (window.AlfredListKit?.restoreSelectValue) window.AlfredListKit.restoreSelectValue(agSel, prevAg, "");
        else if (prevAg && agNames.includes(prevAg)) agSel.value = prevAg;
      }
      const kindSel = $("#agent-prop-filter-kind");
      if (kindSel) {
        const prevK = kindSel.value || "";
        const kinds = Array.from(new Set(props.map((p) => String(p.kind || "")).filter(Boolean))).sort();
        kindSel.innerHTML =
          '<option value="">🏷️ Wszystkie typy</option>' +
          kinds.map((k) => `<option value="${esc(k)}">${esc(k)}</option>`).join("");
        if (window.AlfredListKit?.restoreSelectValue) window.AlfredListKit.restoreSelectValue(kindSel, prevK, "");
        else if (prevK && kinds.includes(prevK)) kindSel.value = prevK;
      }
      ws.renderAgentProposalsList();

      const evBody = $("#agent-events-tbody");
      if (evBody) {
        evBody.innerHTML = events.length
          ? events
              .map(
                (ev) => `<tr>
                  <td style="white-space:nowrap;font-size:11.5px">${_fmtDateShort(ev.created_at)}</td>
                  <td>
                    <code>${esc(ev.event_type)}</code>
                    <div class="muted-note" style="font-size:11px">od: ${esc(ev.source_agent)} • ${esc(ev.scope)}</div>
                  </td>
                  <td style="font-size:11.5px">${(ev.processed_by || []).length ? ev.processed_by.map((x) => `<span class="pill pill-ok" style="font-size:10px">${esc(x)}</span>`).join(" ") : '<span class="muted-note">oczekuje / info</span>'}</td>
                </tr>`
              )
              .join("")
          : '<tr><td colspan="3" class="muted-note">Brak zdarzeń w szynie Event Bus. Uruchom dowolnego agenta powyżej.</td></tr>';
      }

      const runBody = $("#agent-runs-tbody");
      if (runBody) {
        runBody.innerHTML = runs.length
          ? runs
              .map((r) => {
                const sc = r.status === "ok" ? "pill-ok" : r.status === "error" ? "pill-err" : "pill-warn";
                return `<tr>
                  <td style="white-space:nowrap;font-size:11.5px">${_fmtDateShort(r.started_at)}<div class="muted-note">${r.duration_ms || 0} ms</div></td>
                  <td><strong>${esc(r.agent_name)}</strong><div class="muted-note" style="font-size:11px">${esc(r.trigger_type)}${r.trigger_event_id ? ` #${r.trigger_event_id}` : ""}</div></td>
                  <td style="font-size:11.5px"><span class="pill ${sc}" style="font-size:10px">${esc(r.status)}</span> ${esc(r.summary || r.error || "")}</td>
                </tr>`;
              })
              .join("")
          : '<tr><td colspan="3" class="muted-note">Brak zarejestrowanych przebiegów agentów.</td></tr>';
      }
    } catch (err) {
      grid.innerHTML = `<div class="alert alert-err" style="grid-column:1/-1">Błąd ładowania agentów: ${esc(err.message)}</div>`;
    }
  };

  // =========================================================================
  // 6. KNOWLEDGE INBOX AUTOMATIC HYGIENE RULES
  // =========================================================================

  function _readHygieneForm() {
    return {
      reject_stale_events_enabled: !!$("#hyg-stale-on")?.checked,
      stale_events_days: Number($("#hyg-stale-days")?.value || 45),
      stale_events_max_conf: Number($("#hyg-stale-conf")?.value || 0.78),
      reject_low_conf_enabled: !!$("#hyg-lowc-on")?.checked,
      reject_low_conf_below: Number($("#hyg-lowc-val")?.value || 0.45),
      reject_system_noise_enabled: !!$("#hyg-noise-on")?.checked,
      auto_confirm_high_conf_enabled: !!$("#hyg-autoconf-on")?.checked,
      auto_confirm_min_conf: Number($("#hyg-autoconf-val")?.value || 0.96),
    };
  }

  function _applyHygieneForm(r) {
    if (!r) return;
    if ($("#hyg-stale-on")) $("#hyg-stale-on").checked = !!r.reject_stale_events_enabled;
    if ($("#hyg-stale-days")) $("#hyg-stale-days").value = r.stale_events_days ?? 45;
    if ($("#hyg-stale-conf")) $("#hyg-stale-conf").value = r.stale_events_max_conf ?? 0.78;
    if ($("#hyg-lowc-on")) $("#hyg-lowc-on").checked = !!r.reject_low_conf_enabled;
    if ($("#hyg-lowc-val")) $("#hyg-lowc-val").value = r.reject_low_conf_below ?? 0.45;
    if ($("#hyg-noise-on")) $("#hyg-noise-on").checked = !!r.reject_system_noise_enabled;
    if ($("#hyg-autoconf-on")) $("#hyg-autoconf-on").checked = !!r.auto_confirm_high_conf_enabled;
    if ($("#hyg-autoconf-val")) $("#hyg-autoconf-val").value = r.auto_confirm_min_conf ?? 0.96;
  }

  ws.loadHygieneRules = async function loadHygieneRules() {
    if (!$("#hyg-stale-on")) return;
    try {
      const data = await apiJson("/api/memory/inbox/hygiene");
      _applyHygieneForm(data.rules);
    } catch {}
  };

  async function saveHygieneRules({ silent = false } = {}) {
    const res = await apiJson("/api/memory/inbox/hygiene", {
      method: "POST",
      body: JSON.stringify(_readHygieneForm()),
    });
    _applyHygieneForm(res.rules);
    if (!silent) showToast("💾 Zapisano reguły higieny Skrzynki wiedzy");
    return res;
  }

  async function runHygieneRules(dryRun) {
    const box = $("#hygiene-result-box");
    if (box) box.innerHTML = `<div class="muted-note">⏳ ${dryRun ? "Analizuję dopasowania…" : "Stosuję reguły higieny (tworzę snapshot Undo)…"}</div>`;
    await saveHygieneRules({ silent: true });
    const res = await apiJson("/api/memory/inbox/hygiene/run", {
      method: "POST",
      body: JSON.stringify({ dry_run: !!dryRun }),
    });
    if (!box) return;
    const rc = res.rule_counts || {};
    if (dryRun) {
      const delS = (res.delete_samples || []).map((s) => `<li><code>#${s.fact_id ?? s.id}</code> [${esc(s.rule || s.category)}] ${esc(String(s.content || "").slice(0, 110))}</li>`).join("");
      const confS = (res.confirm_samples || []).map((s) => `<li><code>#${s.fact_id ?? s.id}</code> [${esc(s.category)}] ${esc(String(s.content || "").slice(0, 110))}</li>`).join("");
      box.innerHTML = `<div class="alert alert-info">
        <strong>👁️ Podgląd reguł higieny:</strong>
        do odrzucenia: <strong>${res.delete_count || 0}</strong> (przedawnione: ${rc.stale_events || 0}, niska pewność: ${rc.low_confidence || 0}, szum: ${rc.system_noise || 0}) •
        do auto-zatwierdzenia: <strong>${res.confirm_count || 0}</strong>.
        ${delS ? `<div class="mt-4"><strong>Przykłady do odrzucenia:</strong><ul style="margin:4px 0 0 18px;font-size:12px">${delS}</ul></div>` : ""}
        ${confS ? `<div class="mt-4"><strong>Przykłady do zatwierdzenia:</strong><ul style="margin:4px 0 0 18px;font-size:12px">${confS}</ul></div>` : ""}
      </div>`;
    } else {
      const undoBtns = (res.undo_snapshot_ids || [])
        .map((sid) => `<button type="button" class="btn btn-secondary btn-xs" data-undo-snapshot="${esc(sid)}">↩️ Cofnij (${esc(sid.slice(0, 12))})</button>`)
        .join(" ");
      box.innerHTML = `<div class="alert alert-ok" style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
        <span>✅ Zastosowano reguły higieny: odrzucono <strong>${res.deleted || 0}</strong>, zatwierdzono <strong>${res.confirmed || 0}</strong> faktów L3.</span>
        <div class="btn-row">${undoBtns}</div>
      </div>`;
      window.AlfredExt?.loadKnowledgeInbox?.();
      ws.loadSafetySnapshots();
    }
  }

  // =========================================================================
  // 7. AUTOMATIC PRE-DESTRUCTIVE SAFETY SNAPSHOTS & 1-CLICK UNDO
  // =========================================================================

  ws.loadSafetySnapshots = async function loadSafetySnapshots() {
    const box = $("#safety-undo-list");
    if (!box) return;
    try {
      const data = await apiJson("/api/safety/snapshots?limit=20");
      const list = data.snapshots || [];
      box.innerHTML = list.length
        ? list
            .map(
              (s) => `<div class="home-att-row">
                <div>
                  <strong>${esc(s.label || s.kind)}</strong>
                  <span class="pill pill-muted">${esc(s.kind)}</span>
                  <span class="pill pill-blue">${s.items_count ?? 0} poz.</span>
                  <div class="muted-note">${_fmtDateShort(s.created_at)} • ID: <code>${esc(s.snapshot_id)}</code></div>
                </div>
                <button type="button" class="btn btn-secondary btn-xs" data-undo-snapshot="${esc(s.snapshot_id)}">↩️ Cofnij operację</button>
              </div>`
            )
            .join("")
        : '<div class="muted-note">Brak zapisanych punktów przywracania — pojawią się automatycznie przed masową edycją faktów L3, higieną lub scalaniem osób.</div>';
    } catch (err) {
      box.innerHTML = `<div class="alert alert-err">${esc(err.message)}</div>`;
    }
  };

  async function executeSafetyUndo(snapshotId) {
    if (!snapshotId) return;
    if (!confirm("Przywrócić stan sprzed tej operacji z punktu Safety Undo?")) return;
    const res = await apiJson("/api/safety/undo", {
      method: "POST",
      body: JSON.stringify({ snapshot_id: snapshotId }),
    });
    showToast(`↩️ Przywrócono: ${res.label || res.kind} (rekordów: ${res.restored ?? 0})`);
    await ws.loadSafetySnapshots();
    if (activeTab === "memory") window.AlfredExt?.loadKnowledgeInbox?.();
    if (activeTab === "persons") loadPersonsTab().catch(() => {});
  }

  // =========================================================================
  // 8. CHAT SPLIT-VIEW DEBUG INSPECTOR & REPLAY BEFORE/AFTER DIFF
  // =========================================================================

  function setChatInspectorOpen(open) {
    chatInspectorOpen = !!open;
    const pane = $("#chat-inspector-pane");
    const layout = $("#chat-split-layout");
    const btn = $("#btn-chat-toggle-inspector");
    if (pane) pane.classList.toggle("hidden", !chatInspectorOpen);
    if (layout) layout.classList.toggle("is-split", chatInspectorOpen);
    if (btn) btn.classList.toggle("btn-primary", chatInspectorOpen);
    try { localStorage.setItem("alfred_chat_inspector_open", chatInspectorOpen ? "1" : "0"); } catch {}
  }

  function renderInspectorForResult(res, question = "") {
    const body = $("#chat-inspector-body");
    if (!body || !res) return;
    const bridge = window.AlfredBridge;
    const dbgHtml = res.debug_context && bridge?.renderDebugInspector
      ? bridge.renderDebugInspector(res.debug_context).replace("<details class=\"debug-card\">", "<details class=\"debug-card\" open>")
      : `<pre class="code-box">${esc(JSON.stringify(res, null, 2))}</pre>`;
    body.innerHTML = `
      ${question ? `<div class="subcard" style="padding:8px 10px;margin-bottom:8px"><div class="muted-note" style="font-size:11px">Zapytanie:</div><strong>${esc(question)}</strong></div>` : ""}
      ${dbgHtml}`;
  }

  ws.onChatReplyRendered = function onChatReplyRendered(row, res, question) {
    lastInspectedRow = row;
    if (chatInspectorOpen && res) {
      renderInspectorForResult(res, question);
    }
  };

  async function runChatReplayDiff(question, prevRes = null) {
    const q = String(question || "").trim();
    if (!q) return;
    setChatInspectorOpen(true);
    const diffBox = $("#chat-replay-diff-box");
    if (!diffBox) return;
    diffBox.classList.remove("hidden");
    diffBox.innerHTML = `<div class="alert alert-info">⏳ Replay pytania „${esc(q.slice(0, 90))}” (bez zapisu do pamięci)…</div>`;
    try {
      const reqBody = window.AlfredBridge?.getChatRequestContext
        ? window.AlfredBridge.getChatRequestContext(q)
        : { question: q, speaker: "przemek", zone: "biuro", house_mode: "SOLO_PRZEMEK", save_to_memory: false };
      const fresh = await apiJson("/api/chat", {
        method: "POST",
        body: JSON.stringify(reqBody),
      });
      renderInspectorForResult(fresh, `${q} (Replay)`);
      if (!prevRes) {
        diffBox.innerHTML = `<div class="alert alert-ok">
          <strong>🔁 Wynik Replay:</strong>
          <div class="dbg-pills mt-4">
            <span class="pill pill-blue">${esc(fresh.route)}</span>
            <span class="pill pill-purple">${esc(fresh.backend)}${fresh.model_used ? ` (${esc(fresh.model_used)})` : ""}</span>
            <span class="pill pill-muted">TTFT: ${esc(fresh.ttft_ms)} ms • Razem: ${esc(fresh.total_ms)} ms</span>
            <span class="pill pill-muted">L3: ${fresh.l3_used ?? 0} • L2: ${fresh.historical_l2_used ?? 0}</span>
          </div>
          <div class="mt-4" style="font-size:12.5px">${esc(fresh.text || "(brak tekstu)")}</div>
        </div>`;
        return;
      }
      const dTtft = Math.round((Number(fresh.ttft_ms || 0) - Number(prevRes.ttft_ms || 0)) * 10) / 10;
      const dTot = Math.round((Number(fresh.total_ms || 0) - Number(prevRes.total_ms || 0)) * 10) / 10;
      const routeChanged = prevRes.route !== fresh.route;
      const modelChanged = prevRes.model_used !== fresh.model_used;
      const l3Delta = Number(fresh.l3_used || 0) - Number(prevRes.l3_used || 0);
      diffBox.innerHTML = `
        <div class="subcard" style="border-color:rgba(59,130,246,0.45)">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:6px">
            <strong>🔁 Replay Diff (Przed vs Po)</strong>
            <button type="button" class="btn btn-ghost btn-xs" id="btn-replay-diff-dismiss">✖</button>
          </div>
          <div class="dbg-pills mt-4">
            <span class="pill ${routeChanged ? "pill-warn" : "pill-ok"}">Trasa: ${esc(prevRes.route)} → ${esc(fresh.route)}</span>
            <span class="pill ${dTtft <= 0 ? "pill-ok" : "pill-warn"}">Δ TTFT: ${dTtft > 0 ? "+" : ""}${dTtft} ms</span>
            <span class="pill ${dTot <= 0 ? "pill-ok" : "pill-warn"}">Δ Razem: ${dTot > 0 ? "+" : ""}${dTot} ms</span>
            <span class="pill pill-blue">Δ L3: ${l3Delta > 0 ? "+" : ""}${l3Delta} (${prevRes.l3_used ?? 0} → ${fresh.l3_used ?? 0})</span>
            ${modelChanged ? `<span class="pill pill-purple">Model: ${esc(prevRes.model_used)} → ${esc(fresh.model_used)}</span>` : ""}
          </div>
          <div class="replay-diff-grid mt-8">
            <div class="subcard" style="padding:7px 9px">
              <div class="muted-note" style="font-size:11px"><strong>PRZED</strong> (${esc(prevRes.route)} • ${esc(prevRes.ttft_ms)} ms)</div>
              <div class="mt-4" style="font-size:12px">${esc(prevRes.text || "(brak)")}</div>
            </div>
            <div class="subcard" style="padding:7px 9px">
              <div class="muted-note" style="font-size:11px"><strong>PO (TERAZ)</strong> (${esc(fresh.route)} • ${esc(fresh.ttft_ms)} ms)</div>
              <div class="mt-4" style="font-size:12px">${esc(fresh.text || "(brak)")}</div>
            </div>
          </div>
        </div>`;
    } catch (err) {
      diffBox.innerHTML = `<div class="alert alert-err">Błąd Replay: ${esc(err.message)}</div>`;
    }
  }

  // =========================================================================
  // 9. SENTIMENT REPORT EXPORT (.MD) & PRINT/PDF
  // =========================================================================

  function exportSentimentMarkdown() {
    const ov = window.AlfredBridge?.getSentimentLastOverview?.();
    if (!ov) {
      showToast("Najpierw załaduj dane analizy sentymentu", true);
      return;
    }
    const sm = ov.summary || {};
    const desc = ov.descriptive_summary || {};
    const threads = ov.threads || [];
    const lines = [
      `# Raport Analizy Sentymentu — Alfred`,
      ``,
      `- Wygenerowano: ${new Date().toLocaleString("pl-PL")}`,
      `- Średni indeks sentymentu: **${Number(sm.avg_score || 0) >= 0 ? "+" : ""}${Number(sm.avg_score || 0).toFixed(3)}**`,
      `- Przeanalizowane wątki: **${sm.total_threads ?? threads.length}** (pozytywne: ${sm.positive_pct ?? 0}%, neutralne: ${sm.neutral_pct ?? 0}%, negatywne: ${sm.negative_pct ?? 0}%)`,
      ``,
    ];
    if (desc.headline || desc.narrative) {
      lines.push(`## Podsumowanie opisowe`, ``);
      if (desc.headline) lines.push(`**${desc.headline}**`, ``);
      if (desc.narrative) lines.push(desc.narrative, ``);
    }
    if (Array.isArray(ov.by_category) && ov.by_category.length) {
      lines.push(`## Rozbicie według kanału`, ``);
      for (const c of ov.by_category) {
        lines.push(`- **${c.label || c.category}**: indeks ${Number(c.avg_score || 0).toFixed(2)} (${c.threads_count ?? c.count ?? 0} wątków)`);
      }
      lines.push(``);
    }
    if (threads.length) {
      lines.push(`## Ostatnie wątki (${Math.min(30, threads.length)})`, ``);
      for (const t of threads.slice(0, 30)) {
        const sc = Number(t.score || 0);
        lines.push(`- **[${t.label || "neutral"} ${sc >= 0 ? "+" : ""}${sc.toFixed(2)}]** ${t.chat_name || t.zone || t.source_label || "Wątek"} (${_fmtDateShort(t.last_ts || t.started_at)}): ${String(t.excerpt || "").replace(/\s+/g, " ").slice(0, 180)}`);
      }
    }
    const blob = new Blob([lines.join("\n")], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `alfred-sentyment-${new Date().toISOString().slice(0, 10)}.md`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    showToast("📝 Pobrano raport sentymentu (.md)");
  }

  // =========================================================================
  // 10. KG TIMELINE DATE FILTER & EGO-GRAPH ISOLATION (1-2 HOPS)
  // =========================================================================

  function _applyKgFiltersNow() {
    const exp = window.AlfredBridge?.ensureKgExplorer?.();
    if (!exp) return;
    const rawE = kgRawEntities.length ? kgRawEntities : (window.AlfredBridge?.getKgCache?.()?.entities || []);
    const rawR = kgRawRelations.length ? kgRawRelations : (window.AlfredBridge?.getKgCache?.()?.relations || []);

    const dFromStr = ($("#kg-date-from")?.value || "").trim();
    const dToStr = ($("#kg-date-to")?.value || "").trim();
    const sliderDays = Number($("#kg-days-slider")?.value || 0);
    const egoOn = !!$("#kg-ego-isolate")?.checked;
    const egoHops = Math.max(1, Math.min(2, Number($("#kg-ego-hops")?.value || 1)));

    let minTs = dFromStr ? new Date(`${dFromStr}T00:00:00`).getTime() : null;
    const maxTs = dToStr ? new Date(`${dToStr}T23:59:59`).getTime() : null;
    if (!minTs && sliderDays > 0) {
      minTs = Date.now() - sliderDays * 86400 * 1000;
    }

    let rels = rawR;
    if (minTs !== null || maxTs !== null) {
      rels = rawR.filter((r) => {
        if (!r.created_at) return true;
        const ts = new Date(r.created_at).getTime();
        if (Number.isNaN(ts)) return true;
        if (minTs !== null && ts < minTs) return false;
        if (maxTs !== null && ts > maxTs) return false;
        return true;
      });
    }

    let ents = rawE;
    const egoPill = $("#kg-ego-pill");
    const centerName = kgSelectedEgoName || exp.selectedNode?.name || null;

    if (egoOn && centerName) {
      const keepNames = new Set([centerName]);
      for (let hop = 0; hop < egoHops; hop++) {
        const frontier = new Set();
        for (const r of rels) {
          const s = r.subject_name;
          const o = r.object_name;
          if (keepNames.has(s)) frontier.add(o);
          if (keepNames.has(o)) frontier.add(s);
        }
        frontier.forEach((n) => keepNames.add(n));
      }
      rels = rels.filter((r) => keepNames.has(r.subject_name) && keepNames.has(r.object_name));
      ents = rawE.filter((e) => keepNames.has(e.name));
      if (egoPill) {
        egoPill.classList.remove("hidden");
        egoPill.className = "pill pill-purple";
        egoPill.textContent = `🎯 Ego: ${centerName} (${egoHops} skok${egoHops > 1 ? "i" : ""} • ${ents.length} encji)`;
      }
    } else if (minTs !== null || maxTs !== null) {
      const usedNames = new Set();
      for (const r of rels) {
        usedNames.add(r.subject_name);
        usedNames.add(r.object_name);
      }
      ents = rawE.filter((e) => usedNames.has(e.name));
      if (egoPill) {
        egoPill.classList.remove("hidden");
        egoPill.className = "pill pill-blue";
        egoPill.textContent = `🕒 Filtr: ${ents.length} encji • ${rels.length} relacji`;
      }
    } else if (egoPill) {
      if (egoOn) {
        egoPill.classList.remove("hidden");
        egoPill.className = "pill pill-warn";
        egoPill.textContent = "🎯 Kliknij węzeł na grafie, aby odizolować Ego-Graph";
      } else {
        egoPill.classList.add("hidden");
      }
    }

    exp.setData(ents, rels);
  }

  ws.applyKgFilters = function applyKgFilters(entities, relations) {
    kgRawEntities = Array.isArray(entities) ? entities : [];
    kgRawRelations = Array.isArray(relations) ? relations : [];
    _applyKgFiltersNow();
  };

  ws.onKgNodeSelected = function onKgNodeSelected(node) {
    kgSelectedEgoName = node ? node.name : null;
    if ($("#kg-ego-isolate")?.checked) {
      _applyKgFiltersNow();
    }
  };

  ws.onTabLoad = function onTabLoad(tab, sub) {
    if (tab === "system" && sub === "models") {
      initTtsAbSelectors();
    }
  };

  // =========================================================================
  // 11. GLOBAL STT MODELS CONFIGURATION (Pass 1 / Pass 2 / Voice Notes)
  // =========================================================================

  function renderSttConfig(data) {
    if (!data) return;
    const pill = $("#stt-cfg-status-pill");
    if (pill) {
      const p1 = data.pass1_model || data.fast_model || "parakeet-guarded";
      const p2 = data.pass2_model || data.accurate_model || "canary-1b-v2";
      const cpus = [data.fast_cpus ? `P1:${data.fast_cpus}` : "", data.accurate_cpus ? `P2:${data.accurate_cpus}` : ""]
        .filter(Boolean)
        .join(" / ");
      const gwOk = data.gateway ? (data.gateway.ok ? " • Gateway OK" : " • Gateway OFF") : "";
      pill.textContent = `Pass 1: ${p1} → Pass 2: ${p2}${cpus ? ` • CPU ${cpus}` : ""}${gwOk}`;
      pill.className = "pill pill-ok";
    }
    if ($("#stt-cfg-pass1")) $("#stt-cfg-pass1").value = data.pass1_model || "parakeet-guarded";
    if ($("#stt-cfg-pass2")) $("#stt-cfg-pass2").value = data.pass2_model || "canary-1b-v2";
    if ($("#stt-cfg-refine")) $("#stt-cfg-refine").value = data.refine_mode || "always";
    if ($("#stt-cfg-guard")) $("#stt-cfg-guard").value = data.guard_mode || "guarded";
    if ($("#stt-cfg-fast-threads")) $("#stt-cfg-fast-threads").value = data.fast_threads ?? 2;
    if ($("#stt-cfg-acc-threads")) $("#stt-cfg-acc-threads").value = data.accurate_threads ?? 4;
    if ($("#stt-cfg-beam")) $("#stt-cfg-beam").value = data.accurate_beam ?? 2;

    const cards = $("#stt-models-cards");
    if (cards && Array.isArray(data.models)) {
      const activeP1 = data.pass1_model;
      const activeP2 = data.pass2_model;
      const visibleModels = data.models.filter((m) => m.id !== "none");
      cards.innerHTML = visibleModels
        .map((m) => {
          const isP1 = m.id === activeP1;
          const isP2 = m.id === activeP2;
          const border = (isP1 || isP2) ? "border-color:rgba(59,130,246,0.55)" : "";
          const instPill = m.installed
            ? `<span class="pill pill-ok">✅ Zainstalowany${m.size_mb > 0 ? ` (${m.size_mb} MB)` : ""}</span>`
            : `<span class="pill pill-warn">☁️ Brak na dysku</span>`;
          const activeBadges = [
            isP1 ? '<span class="pill pill-blue">⚡ Pass 1</span>' : "",
            isP2 ? '<span class="pill pill-purple">🎯 Pass 2</span>' : "",
          ].filter(Boolean).join(" ");
          return `<div class="subcard" style="${border}">
            <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:6px;flex-wrap:wrap">
              <strong style="font-size:12.5px">${esc(m.label || m.id)}</strong>
              ${instPill}
            </div>
            <div class="dbg-pills mt-4">
              ${activeBadges}
              <span class="pill pill-muted">WER PL: ${esc(m.wer_pl || "—")}</span>
              <span class="pill pill-muted">${esc(m.speed_hint || "")}</span>
            </div>
            <div class="muted-note mt-4" style="font-size:11.5px">${esc(m.notes || "")}</div>
          </div>`;
        })
        .join("");
    }
  }

  ws.loadSttConfig = async function loadSttConfig() {
    if (!$("#stt-global-card")) return;
    try {
      const data = await apiJson("/api/audio/stt/config");
      renderSttConfig(data);
    } catch (err) {
      if ($("#stt-cfg-status-pill")) {
        $("#stt-cfg-status-pill").textContent = `Błąd: ${err.message}`;
        $("#stt-cfg-status-pill").className = "pill pill-err";
      }
    }
  };

  async function saveSttConfig() {
    const btn = $("#btn-stt-cfg-save");
    const box = $("#stt-cfg-result");
    const restart = !!$("#stt-cfg-restart")?.checked;
    const p2 = $("#stt-cfg-pass2")?.value || "canary-1b-v2";
    const payload = {
      pass1_model: $("#stt-cfg-pass1")?.value || "parakeet-guarded",
      pass2_model: p2,
      accurate_model: p2,
      refine_mode: $("#stt-cfg-refine")?.value || "always",
      guard_mode: $("#stt-cfg-guard")?.value || "guarded",
      fast_threads: Number($("#stt-cfg-fast-threads")?.value || 2),
      accurate_threads: Number($("#stt-cfg-acc-threads")?.value || 4),
      accurate_beam: Number($("#stt-cfg-beam")?.value || 2),
      restart_services: restart,
    };
    if (btn) btn.disabled = true;
    if (box) box.innerHTML = `<div class="muted-note">⏳ Zapisuję konfigurację STT${restart ? " i restartuję audio-gateway + orchestrator" : ""}…</div>`;
    try {
      const res = await apiJson("/api/audio/stt/config", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      renderSttConfig(res);
      const rInfo = Object.entries(res.restarted || {})
        .map(([k, v]) => `${k}: ${v?.ok === false ? `błąd (${v.error || "?"})` : "zrestartowano"}`)
        .join(", ");
      if (box) {
        box.innerHTML = `<div class="alert alert-ok">✅ Zapisano modele STT: <strong>Pass 1 = ${esc(res.pass1_model)}</strong>, <strong>Pass 2 = ${esc(res.pass2_model)}</strong> (${esc(res.refine_mode)}), głosówki = <strong>${esc(res.guard_mode)}</strong>.${rInfo ? ` Usługi: ${esc(rInfo)}.` : ""}</div>`;
      }
      showToast("💾 Zapisano globalną konfigurację modeli STT");
    } catch (err) {
      if (box) box.innerHTML = `<div class="alert alert-err">Błąd zapisu STT: ${esc(err.message)}</div>`;
      showToast(err.message, true);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  // =========================================================================
  // 12. SENTIMENT ADAPTIVE LEARNING (E5 k-NN + User Overrides + Sandbox)
  // =========================================================================

  function _sentLabelBadge(lbl, score) {
    const sc = Number(score || 0);
    const sign = sc >= 0 ? "+" : "";
    if (lbl === "positive") return `<span class="pill pill-ok">😊 Pozytywny (${sign}${sc.toFixed(2)})</span>`;
    if (lbl === "negative") return `<span class="pill pill-err">⚡ Napięty (${sign}${sc.toFixed(2)})</span>`;
    return `<span class="pill pill-blue">⚖️ Neutralny (${sign}${sc.toFixed(2)})</span>`;
  }

  function renderSentimentLearning(data) {
    const tbody = $("#sent-learn-tbody");
    const cntPill = $("#sent-learn-cnt");
    if (!tbody) return;
    const items = data.items || [];
    const byL = data.by_label || {};
    if (cntPill) {
      const e5Tag = data.semantic_active ? "E5 aktywne" : "leksykon";
      cntPill.textContent = `${data.total ?? items.length} przykładów (+${byL.positive || 0} / =${byL.neutral || 0} / -${byL.negative || 0}) • ${e5Tag}`;
      cntPill.className = `pill ${(data.total || items.length) > 0 ? "pill-ok" : "pill-muted"}`;
    }
    tbody.innerHTML = items.length
      ? items
          .map((ex) => {
            const emos = (ex.emotions || []).map((em) => `<span class="pill pill-muted">${esc(em)}</span>`).join(" ");
            return `<tr>
              <td><code>#${ex.example_id}</code></td>
              <td style="max-width:380px">
                <div style="font-size:12.5px;white-space:pre-wrap">${esc(ex.text_sample)}</div>
                ${ex.note ? `<div class="muted-note mt-4">📝 ${esc(ex.note)}</div>` : ""}
                ${emos ? `<div class="dbg-pills mt-4">${emos}</div>` : ""}
              </td>
              <td>${_sentLabelBadge(ex.label, ex.score)}</td>
              <td class="muted-note">${esc(ex.source || "manual")}</td>
              <td class="muted-note">${_fmtDateShort(ex.created_at)}</td>
              <td><button type="button" class="btn btn-danger btn-xs" data-del-sent-learn="${ex.example_id}" title="Usuń przykład uczący i przeładuj silnik sentymentu">🗑️ Usuń</button></td>
            </tr>`;
          })
          .join("")
      : '<tr><td colspan="6" class="muted-note">Brak wyuczonych przykładów dla tego filtra. Popraw dowolny wątek/wiadomość albo dodaj własny przykład powyżej.</td></tr>';
  }

  ws.loadSentimentLearning = async function loadSentimentLearning() {
    if (!$("#sent-learn-tbody")) return;
    const q = ($("#sent-learn-q")?.value || "").trim();
    const lbl = ($("#sent-learn-filter-lbl")?.value || "").trim();
    try {
      const data = await apiJson(`/api/sentiment/learning?q=${encodeURIComponent(q)}&label=${encodeURIComponent(lbl)}&limit=150`);
      renderSentimentLearning(data);
    } catch (err) {
      $("#sent-learn-tbody").innerHTML = `<tr><td colspan="6" class="alert alert-err">${esc(err.message)}</td></tr>`;
    }
  };

  async function addSentimentLearningExample() {
    const text = ($("#sent-learn-text")?.value || "").trim();
    const label = $("#sent-learn-label")?.value || "positive";
    const rawScore = ($("#sent-learn-score")?.value || "").trim();
    const note = ($("#sent-learn-note")?.value || "").trim();
    if (text.length < 3) {
      showToast("Wpisz co najmniej 3 znaki tekstu do nauczenia", true);
      return;
    }
    const btn = $("#btn-sent-learn-add");
    if (btn) btn.disabled = true;
    try {
      const payload = { text_sample: text, label, note };
      if (rawScore !== "") payload.score = Number(rawScore);
      const res = await apiJson("/api/sentiment/learning/add", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      if ($("#sent-learn-text")) $("#sent-learn-text").value = "";
      if ($("#sent-learn-score")) $("#sent-learn-score").value = "";
      if ($("#sent-learn-note")) $("#sent-learn-note").value = "";
      showToast(`🎓 Nauczono przykład #${res.example_id} (w pamięci: ${res.loaded_in_memory ?? 0})`);
      await ws.loadSentimentLearning();
      if (($("#sent-learn-test-q")?.value || "").trim()) {
        await testSentimentLearning();
      }
    } catch (err) {
      showToast(`Błąd zapisu przykładu: ${err.message}`, true);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function syncSentimentLearningOverrides() {
    const btn = $("#btn-sent-learn-sync");
    if (btn) btn.disabled = true;
    try {
      const res = await apiJson("/api/sentiment/learning/sync-overrides", {
        method: "POST",
        body: "{}",
      });
      showToast(`📚 Zaimportowano ${res.imported ?? 0} korekt (wątki: ${res.threads_imported ?? 0}, wiadomości: ${res.records_imported ?? 0}; w pamięci: ${res.loaded_in_memory ?? 0})`);
      await ws.loadSentimentLearning();
    } catch (err) {
      showToast(`Błąd synchronizacji korekt: ${err.message}`, true);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function testSentimentLearning() {
    const text = ($("#sent-learn-test-q")?.value || "").trim();
    const out = $("#sent-learn-test-out");
    if (!text) {
      showToast("Wpisz zdanie do sprawdzenia", true);
      return;
    }
    if (out) out.innerHTML = '<div class="muted-note">⏳ Oceniam lokalnie (E5 + wyuczone przykłady)…</div>';
    try {
      const r = await apiJson("/api/sentiment/learning/test", {
        method: "POST",
        body: JSON.stringify({ text }),
      });
      const isLearned = String(r.analyzer || "").includes("+learned");
      const infPct = Math.round(Number(r.learned_influence || 0) * 100);
      const emos = (r.emotions || []).map((em) => `<span class="pill pill-muted">${esc(em)}</span>`).join(" ");
      const matches = r.matched_examples || [];
      const matchHtml = matches.length
        ? `<div class="mt-8"><strong style="font-size:11.5px">🎯 Dopasowane wyuczone przykłady (${matches.length}):</strong><ul style="margin:4px 0 0 16px;font-size:11.5px">${matches
            .map(
              (m) => `<li><code>#${m.example_id ?? "?"}</code> ${_sentLabelBadge(m.label, m.score)} <span class="pill pill-purple">${Math.round(Number(m.similarity || 0) * 100)}% (${esc(m.mode || "e5")})</span> — „${esc(m.text_sample)}”</li>`
            )
            .join("")}</ul></div>`
        : '<div class="muted-note mt-4" style="font-size:11.5px">Brak bliskich wyuczonych przykładów (ocena z bazowego modelu E5 + leksykonu).</div>';
      if (out) {
        out.innerHTML = `<div class="dbg-pills">
          ${_sentLabelBadge(r.label, r.score)}
          <span class="pill ${isLearned ? "pill-purple" : "pill-muted"}">${isLearned ? "🎓 " : ""}${esc(r.analyzer || "lexicon")}</span>
          <span class="pill pill-muted">Pewność: ${Math.round(Number(r.confidence || 0) * 100)}%</span>
          ${infPct > 0 ? `<span class="pill pill-ok">Wpływ uczenia: ${infPct}%</span>` : ""}
          ${emos}
        </div>${matchHtml}`;
      }
    } catch (err) {
      if (out) out.innerHTML = `<div class="alert alert-err">${esc(err.message)}</div>`;
    }
  }

  // =========================================================================
  // 13. MULTI-CALENDAR INTEGRATIONS (Google Calendar R/W + ICS Feeds)
  // =========================================================================

  let calOverviewCache = null;

  const CAL_CAT_BADGES = {
    shared: ["pill-ok", "💑 Wspólny"],
    private: ["pill-vault", "🔐 Prywatny"],
    work: ["pill-warn", "💼 Służbowy"],
    family: ["pill-blue", "👨‍👩‍👦 Rodzinny"],
  };

  function _syncCalSourceFormVisibility() {
    const t = $("#cal-src-type")?.value || "google";
    $("#cal-src-google-fields")?.classList.toggle("hidden", t !== "google");
    $("#cal-src-ics-fields")?.classList.toggle("hidden", t !== "ics");
    const defChk = $("#cal-src-default-write");
    if (defChk) {
      const canW = t === "google" && ($("#cal-src-access-mode")?.value || "read_write") === "read_write";
      defChk.disabled = !canW;
      if (!canW) defChk.checked = false;
    }
  }

  function _syncCalScopeDefaults() {
    const cat = $("#cal-src-category")?.value || "shared";
    const ownSel = $("#cal-src-owner");
    const scSel = $("#cal-src-scope");
    const wbChk = $("#cal-src-work-busy");
    if (cat === "shared" || cat === "family") {
      if (ownSel && !$("#cal-src-id")?.value) ownSel.value = "household";
      if (scSel) scSel.value = "HOUSEHOLD";
      if (wbChk) wbChk.checked = false;
    } else if (cat === "work") {
      const defUid = window.AlfredAuth?.getCurrentUserId?.() || window.AlfredHousehold?.primaryAdultId?.() || "przemek";
      if (ownSel && ownSel.value === "household") ownSel.value = defUid;
      const o = ownSel?.value || defUid;
      if (scSel) scSel.value = `PRIVATE:${o}`;
      if (wbChk && !$("#cal-src-id")?.value) wbChk.checked = true;
    } else if (cat === "private") {
      const defUid = window.AlfredAuth?.getCurrentUserId?.() || window.AlfredHousehold?.primaryAdultId?.() || "przemek";
      if (ownSel && ownSel.value === "household") ownSel.value = defUid;
      const o = ownSel?.value || defUid;
      if (scSel) scSel.value = `PRIVATE:${o}`;
    }
  }

  function _resetCalSourceForm() {
    if ($("#cal-src-id")) $("#cal-src-id").value = "";
    if ($("#cal-src-form-title")) $("#cal-src-form-title").textContent = "➕ Dodaj kalendarz (Google Calendar R/W lub ICS)";
    $("#btn-cal-src-cancel-edit")?.classList.add("hidden");
    if ($("#cal-src-name")) $("#cal-src-name").value = "";
    if ($("#cal-src-ics-url")) $("#cal-src-ics-url").value = "";
    if ($("#cal-src-google-id")) $("#cal-src-google-id").value = "primary";
    if ($("#cal-src-default-write")) $("#cal-src-default-write").checked = false;
    if ($("#cal-src-work-busy")) $("#cal-src-work-busy").checked = false;
    if ($("#cal-src-enabled")) $("#cal-src-enabled").checked = true;
    _syncCalSourceFormVisibility();
  }

  function renderCalendarsOverview(data) {
    if (!data) return;
    calOverviewCache = data;
    const st = data.stats || {};
    const cals = data.calendars || [];
    const accs = data.accounts || [];
    const legacy = data.legacy_ics_feeds || [];

    const navB = $("#nav-badge-calendars");
    if (navB) {
      navB.textContent = String(st.total || 0);
      navB.classList.toggle("hidden", !(st.total > 0));
    }
    const hdr = $("#cal-header-pill");
    if (hdr) {
      hdr.textContent = `${st.total || 0} kalendarzy • ${st.rw_count || 0} R/W • ${st.accounts_connected || 0} kont Google`;
      hdr.className = `pill ${st.rw_count > 0 ? "pill-ok" : (st.total > 0 ? "pill-blue" : "pill-muted")}`;
    }
    const pills = $("#cal-summary-pills");
    if (pills) {
      pills.innerHTML = [
        `<span class="pill ${st.rw_count > 0 ? "pill-ok" : "pill-warn"}">✏️ Google R/W (zapis): <strong>${st.rw_count || 0}</strong></span>`,
        `<span class="pill pill-blue">🟢 Google ogółem: ${st.google_count || 0}</span>`,
        `<span class="pill pill-muted">📄 ICS (.ics): ${st.ics_count || 0}</span>`,
        `<span class="pill ${st.accounts_connected > 0 ? "pill-ok" : "pill-muted"}">🔑 Konta Google: ${st.accounts_connected || 0} / ${st.accounts_total || 0}</span>`,
      ].join("");
    }

    // Legacy .env ICS box
    const legBox = $("#cal-legacy-ics-box");
    if (legBox) {
      if (legacy.length) {
        legBox.classList.remove("hidden");
        legBox.innerHTML = `<div class="alert alert-info">
          <strong>📄 Wykryto ${legacy.length} feed(y) ICS z <code>.env</code> (<code>ALFRED_CALENDAR_ICS_URLS</code>):</strong>
          <div class="mt-4">${legacy
            .map(
              (l, idx) => `<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-top:4px;flex-wrap:wrap">
                <span><code>${esc(l.url.slice(0, 80))}</code> <span class="pill pill-muted">${esc(l.scope)}</span></span>
                <button type="button" class="btn btn-secondary btn-xs" data-cal-migrate-legacy="${idx}">📥 Przenieś do bazy</button>
              </div>`
            )
            .join("")}</div>
        </div>`;
      } else {
        legBox.classList.add("hidden");
        legBox.innerHTML = "";
      }
    }

    // Main sources table
    const tbody = $("#cal-sources-tbody");
    if (tbody) {
      tbody.innerHTML = cals.length
        ? cals
            .map((c) => {
              const [catCls, catLbl] = CAL_CAT_BADGES[c.category] || ["pill-muted", c.category || "shared"];
              const isGoogle = c.source_type === "google";
              const isRw = isGoogle && c.access_mode === "read_write";
              const srcBadge = isGoogle
                ? `<span class="pill ${isRw ? "pill-ok" : "pill-blue"}">${isRw ? "🟢 Google R/W" : "🟢 Google R/O"}</span>`
                : `<span class="pill pill-muted">📄 ICS (R/O)</span>`;
              const subSrc = isGoogle
                ? `${esc(c.account_email || c.account_label || "Google")} • <code>${esc(c.google_calendar_id)}</code>`
                : `<code>${esc(String(c.ics_url || "").slice(0, 56))}${String(c.ics_url || "").length > 56 ? "…" : ""}</code>`;
              const syncCell = c.last_error
                ? `<span class="pill pill-err" title="${esc(c.last_error)}">⚠️ Błąd</span><div class="muted-note mt-4" style="font-size:11px">${esc(c.last_error.slice(0, 64))}</div>`
                : `<span class="pill pill-muted">${c.events_count || 0} wyd.</span><div class="muted-note mt-4" style="font-size:11px">${_fmtDateShort(c.last_sync_at)}</div>`;
              const defCell = isRw
                ? `<button type="button" class="btn ${c.is_default_write ? "btn-primary" : "btn-secondary"} btn-xs" data-cal-set-default="${c.calendar_id}" title="Ustaw jako domyślny kalendarz zapisu dla zakresu ${esc(c.scope)}">${c.is_default_write ? "⭐ Domyślny" : "☆ Ustaw"}</button>`
                : '<span class="muted-note">— (R/O)</span>';
              return `<tr style="${c.enabled ? "" : "opacity:0.55"}">
                <td>
                  <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
                    <span style="display:inline-block;width:10px;height:10px;border-radius:50%;background:${esc(c.color || "#3b82f6")}"></span>
                    <strong>${esc(c.name)}</strong>
                    ${c.enabled ? "" : '<span class="pill pill-muted">WYŁ.</span>'}
                  </div>
                  <div class="dbg-pills mt-4">
                    <span class="pill ${catCls}">${catLbl}</span>
                    ${c.is_work_busy ? '<span class="pill pill-warn">🙈 work_busy</span>' : ""}
                  </div>
                </td>
                <td>
                  ${srcBadge}
                  <div class="muted-note mt-4" style="font-size:11px">${subSrc}</div>
                </td>
                <td>
                  ${scopePillHtml(c.scope)}
                  <div class="muted-note mt-4" style="font-size:11px">właściciel: ${esc(c.owner_id)}</div>
                </td>
                <td>${defCell}</td>
                <td>${syncCell}</td>
                <td>
                  <div class="btn-row" style="gap:4px">
                    <button type="button" class="btn btn-secondary btn-xs" data-cal-test="${c.calendar_id}" title="Przetestuj pobieranie wydarzeń">🔄 Test</button>
                    <button type="button" class="btn btn-secondary btn-xs" data-cal-edit="${c.calendar_id}" title="Edytuj kalendarz">✏️</button>
                    <button type="button" class="btn btn-danger btn-xs" data-cal-del="${c.calendar_id}" title="Usuń kalendarz">🗑️</button>
                  </div>
                </td>
              </tr>`;
            })
            .join("")
        : '<tr><td colspan="6" class="muted-note">Brak skonfigurowanych kalendarzy — dodaj kalendarz ICS poniżej albo połącz konto Google (OAuth2 / Service Account), aby włączyć odczyt i zapis R/W.</td></tr>';
    }

    // Populate account dropdown in add/edit source form
    const accSel = $("#cal-src-account-id");
    if (accSel) {
      const prevA = accSel.value;
      if (accs.length) {
        accSel.innerHTML = accs
          .map(
            (a) =>
              `<option value="${a.account_id}">${esc(a.label)}${a.email ? ` (${esc(a.email)})` : ""} [${a.status === "connected" ? "OK" : a.status}]</option>`
          )
          .join("");
        if (prevA && accs.some((a) => String(a.account_id) === String(prevA))) accSel.value = prevA;
      } else {
        accSel.innerHTML = '<option value="">— brak podpiętych kont Google (dodaj w zakładce Konta Google) —</option>';
      }
    }

    // Accounts list in subtab 2
    if ($("#cal-acc-cnt-pill")) $("#cal-acc-cnt-pill").textContent = `${accs.length} kont`;
    const accList = $("#cal-accounts-list");
    if (accList) {
      accList.innerHTML = accs.length
        ? accs
            .map((a) => {
              const stCls = a.status === "connected" ? "pill-ok" : (a.status === "error" ? "pill-err" : "pill-warn");
              const stLbl = a.status === "connected" ? "🟢 Połączono" : (a.status === "error" ? "🔴 Błąd" : "⏳ Oczekuje na kod");
              const m = a.credentials_meta || {};
              const saCopy = m.service_email
                ? `<button type="button" class="btn btn-secondary btn-xs" data-cal-copy-text="${esc(m.service_email)}" title="Skopiuj adres Service Account, aby udostępnić mu kalendarze w Google Calendar">📋 Kopiuj email SA</button>`
                : "";
              return `<div class="subcard" style="padding:10px 12px">
                <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
                  <div>
                    <strong>${esc(a.label)}</strong>
                    <span class="pill ${stCls}">${stLbl}</span>
                    <span class="pill pill-purple">${a.auth_type === "service_account" ? "🛡️ Service Account" : "🌐 OAuth2"}</span>
                    <span class="pill pill-muted">${a.calendars_count || 0} kal.</span>
                    <div class="muted-note mt-4" style="font-size:12px">
                      ${a.email ? `<code>${esc(a.email)}</code> • ` : ""}właściciel: <strong>${esc(a.owner_id)}</strong>
                      ${m.client_id_masked ? ` • client: <code>${esc(m.client_id_masked)}</code>` : ""}
                      ${a.last_sync_at ? ` • ost. sync: ${_fmtDateShort(a.last_sync_at)}` : ""}
                    </div>
                    ${a.last_error ? `<div class="alert alert-err mt-4" style="padding:5px 8px;font-size:11.5px">${esc(a.last_error)}</div>` : ""}
                  </div>
                  <div class="btn-row" style="gap:6px">
                    ${saCopy}
                    ${a.status === "connected" ? `<button type="button" class="btn btn-primary btn-xs" data-cal-discover="${a.account_id}">🔍 Wykryj kalendarze</button>` : ""}
                    <button type="button" class="btn btn-danger btn-xs" data-cal-del-acc="${a.account_id}">🗑️ Odłącz</button>
                  </div>
                </div>
              </div>`;
            })
            .join("")
        : '<div class="muted-note">Brak podłączonych kont Google. Skonfiguruj konto OAuth2 albo Service Account poniżej.</div>';
    }

    // Update OAuth redirect URI placeholder if untouched
    const redirInput = $("#gcal-oauth-redir");
    if (redirInput && !redirInput.dataset.userEdited && data.oauth_localhost_callback_url) {
      redirInput.value = data.oauth_localhost_callback_url;
    }

    // Populate Events subtab dropdowns (R/W targets + filter)
    const rwCals = cals.filter((c) => c.enabled && c.source_type === "google" && c.access_mode === "read_write");
    if ($("#cal-rw-avail-pill")) {
      $("#cal-rw-avail-pill").textContent = `${rwCals.length} kalendarzy R/W`;
      $("#cal-rw-avail-pill").className = `pill ${rwCals.length > 0 ? "pill-ok" : "pill-warn"}`;
    }
    const evCalSel = $("#cal-ev-calendar");
    if (evCalSel) {
      const prev = evCalSel.value;
      evCalSel.innerHTML = rwCals.length
        ? rwCals
            .map(
              (c) =>
                `<option value="${c.calendar_id}">${c.is_default_write ? "⭐ " : ""}${esc(c.name)} (${esc(c.scope)} • ${esc(c.category)})</option>`
            )
            .join("")
        : '<option value="">— brak kalendarzy Google w trybie R/W —</option>';
      if (prev && rwCals.some((c) => String(c.calendar_id) === String(prev))) evCalSel.value = prev;
    }
    const filtCalSel = $("#cal-ev-filter-cal");
    if (filtCalSel) {
      const prevF = filtCalSel.value;
      filtCalSel.innerHTML =
        '<option value="">🌐 Wszystkie kalendarze</option>' +
        cals.map((c) => `<option value="${c.calendar_id}">${esc(c.name)} (${esc(c.source_type)})</option>`).join("");
      if (window.AlfredListKit?.restoreSelectValue) window.AlfredListKit.restoreSelectValue(filtCalSel, prevF, "");
      else if (prevF && cals.some((c) => String(c.calendar_id) === String(prevF))) filtCalSel.value = prevF;
    }

    // Default start datetime-local in event creation form (+1h rounded)
    const stInp = $("#cal-ev-start");
    if (stInp && !stInp.value) {
      const d = new Date(Date.now() + 3600 * 1000);
      d.setMinutes(0, 0, 0);
      const pad = (n) => String(n).padStart(2, "0");
      stInp.value = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:00`;
    }
  }

  ws.loadCalendarsOverview = async function loadCalendarsOverview() {
    if (!$("#tab-calendars")) return;
    try {
      const data = await apiJson("/api/calendars/overview");
      renderCalendarsOverview(data);
    } catch (err) {
      if ($("#cal-header-pill")) {
        $("#cal-header-pill").textContent = `Błąd: ${err.message}`;
        $("#cal-header-pill").className = "pill pill-err";
      }
    }
  };

  function _renderCalendarConcernsCell(ev) {
    const list = Array.isArray(ev.concerns) && ev.concerns.length ? ev.concerns : [];
    const lbl = String(ev.concerns_label || "").trim() || "Wspólne / Dom";
    const method = String(ev.concerns_method || "");
    const confPct = ev.concerns_confidence ? `${Math.round(Number(ev.concerns_confidence) * 100)}%` : "";
    const tip = [ev.concerns_reason || "", confPct ? `pewność ${confPct}` : ""].filter(Boolean).join(" • ");

    let cls = "pill-muted";
    let ico = "🏠";
    if (list.length === 1) {
      const hh = window.AlfredHousehold;
      const who = String(list[0] || "").toLowerCase();
      if (hh?.isChild?.(who)) { cls = "pill-ok"; ico = "🧒"; }
      else {
        const aIdx = (hh?.adultIds?.() || []).indexOf(who);
        cls = aIdx === 1 ? "pill-purple" : "pill-blue";
        ico = aIdx === 1 ? "👩" : "👤";
      }
    }
    else if (list.length >= 3) { cls = "pill-warn"; ico = "👨‍👩‍👦"; }
    else if (list.length === 2) { cls = "pill-blue"; ico = "👥"; }

    const mLabels = {
      prefix: "prefiks",
      mention: "wzmianka",
      attendee: "uczestnik",
      semantic: "semantyka",
      calendar_owner: "kalendarz",
      shared_default: "domyślne",
    };
    const mTxt = mLabels[method] || "";
    const mNote = mTxt ? `<div class="muted-note mt-4" style="font-size:10.5px">${esc(mTxt)}${confPct && method === "semantic" ? ` • ${confPct}` : ""}</div>` : "";
    return `<span class="pill ${cls}" title="${esc(tip)}">${ico} ${esc(lbl)}</span>${mNote}`;
  }

  let _calEventsLastRows = [];

  function _renderCalendarEventsTable() {
    const tbody = $("#cal-events-tbody");
    if (!tbody) return;
    const personF = ($("#cal-ev-filter-person")?.value || "").trim().toLowerCase();
    const bucketF = ($("#cal-ev-filter-bucket")?.value || "").trim().toLowerCase();
    const descTiming = (ev) =>
      window.AlfredBridge?.describeCalendarTimingClient
        ? window.AlfredBridge.describeCalendarTimingClient(ev)
        : {
            day_bucket: ev.day_bucket || "",
            bucket_label: ev.bucket_label || ev.relative_label || "",
            relative_label: ev.relative_label || "",
            date_short: ev.date_short || (typeof window.fmtDateOnly === "function" ? window.fmtDateOnly(String(ev.start || "").slice(0, 10)) : String(ev.start || "").slice(0, 10)),
            time_label: ev.time_label || (ev.all_day ? "cały dzień" : _fmtDateShort(ev.start)),
            week_diff: typeof ev.week_diff === "number" ? ev.week_diff : null,
          };
    const dayPill = (ev) =>
      window.AlfredBridge?.calendarDayPillHtml
        ? window.AlfredBridge.calendarDayPillHtml(ev)
        : (ev.relative_label ? `<span class="pill pill-blue cal-day-pill">${esc(ev.relative_label)}</span>` : "");

    const evs = _calEventsLastRows.filter((ev) => {
      const mf = window.AlfredListKit?.matchesMultiFilter;
      if (personF) {
        const list = Array.isArray(ev.concerns) ? ev.concerns.map((x) => String(x).toLowerCase()) : [];
        const testP = (arr, tok) => {
          const tl = tok.toLowerCase();
          if (tl === "household") return !arr.length || arr.includes("household") || arr.length >= 2;
          return arr.includes(tl);
        };
        if (mf ? !mf(list, personF, { test: testP }) : !testP(list, personF)) return false;
      }
      if (bucketF) {
        const t = descTiming(ev);
        const testB = (timing, tok) => {
          const tl = tok.toLowerCase();
          if (tl === "today") return timing.day_bucket === "today";
          if (tl === "tomorrow") return timing.day_bucket === "tomorrow";
          if (tl === "this_week") return timing.week_diff !== null ? timing.week_diff === 0 : ["today", "tomorrow", "this_week"].includes(timing.day_bucket);
          if (tl === "next_week") return timing.day_bucket === "next_week" || timing.week_diff === 1;
          if (tl === "later") return timing.day_bucket === "in_2_weeks" || timing.day_bucket === "later" || (timing.week_diff !== null && timing.week_diff >= 2);
          return true;
        };
        if (mf ? !mf(t, bucketF, { test: testB }) : !testB(t, bucketF)) return false;
      }
      return true;
    });
    const anyFilter = !!(personF || bucketF);
    if ($("#cal-events-cnt-pill")) {
      $("#cal-events-cnt-pill").textContent = anyFilter ? `${evs.length} / ${_calEventsLastRows.length} wydarzeń` : `${evs.length} wydarzeń`;
    }
    const rwSet = new Set(
      (calOverviewCache?.calendars || [])
        .filter((c) => c.source_type === "google" && c.access_mode === "read_write")
        .map((c) => c.calendar_id)
    );
    if (!evs.length) {
      tbody.innerHTML = '<tr><td colspan="6" class="muted-note">Brak nadchodzących wydarzeń pasujących do wybranych filtrów.</td></tr>';
      return;
    }
    let lastBucket = null;
    const rows = [];
    for (const ev of evs) {
      const t = descTiming(ev);
      if (t.bucket_label && t.bucket_label !== lastBucket) {
        lastBucket = t.bucket_label;
        rows.push(`<tr class="cal-day-group-row"><td colspan="6">📅 ${esc(t.bucket_label)}</td></tr>`);
      }
      const canDel = ev.source_type === "google" && ev.google_event_id && rwSet.has(ev.calendar_id);
      rows.push(`<tr data-cal-date="${esc(String(ev.start || "").slice(0, 10))}" data-cal-end="${esc(ev.end_date_inclusive || "")}">
        <td style="white-space:nowrap">
          <div>${dayPill(ev)}</div>
          <div class="mt-4"><strong>${esc(t.date_short)}</strong></div>
          <div class="muted-note" style="font-size:11.5px">${esc(t.time_label)}</div>
        </td>
        <td>
          <strong>${esc(ev.title)}</strong>
          ${ev.description ? `<div class="muted-note mt-4" style="font-size:11.5px">${esc(ev.description.slice(0, 160))}</div>` : ""}
        </td>
        <td>${_renderCalendarConcernsCell(ev)}</td>
        <td>
          <div style="display:flex;align-items:center;gap:5px;flex-wrap:wrap">
            <span style="display:inline-block;width:9px;height:9px;border-radius:50%;background:${esc(ev.color || "#3b82f6")}"></span>
            <span>${esc(ev.calendar_name || "Kalendarz")}</span>
          </div>
          <div class="mt-4">${scopePillHtml(ev.scope)}</div>
        </td>
        <td>
          ${ev.location ? `<div>📍 ${esc(ev.location)}</div>` : '<span class="muted-note">—</span>'}
          ${!ev.all_day && ev.travel_minutes > 0 ? `<div class="muted-note mt-4" style="font-size:11px">🚗 ${esc(ev.travel_label)}</div>` : ""}
        </td>
        <td>
          <div class="btn-row" style="gap:4px">
            ${ev.html_link ? `<a href="${esc(ev.html_link)}" target="_blank" rel="noopener" class="btn btn-secondary btn-xs">🔗 Google</a>` : ""}
            ${canDel ? `<button type="button" class="btn btn-danger btn-xs" data-cal-del-ev="${esc(ev.google_event_id)}" data-cal-del-ev-cid="${ev.calendar_id}">🗑️ Usuń</button>` : ""}
          </div>
        </td>
      </tr>`);
    }
    tbody.innerHTML = rows.join("");
  }

  ws.loadCalendarEvents = async function loadCalendarEvents() {
    const tbody = $("#cal-events-tbody");
    if (!tbody) return;
    const days = Number($("#cal-ev-filter-days")?.value || 14);
    const cid = ($("#cal-ev-filter-cal")?.value || "").trim();
    tbody.innerHTML = '<tr><td colspan="6" class="muted-note">⏳ Pobieram wydarzenia ze wszystkich kalendarzy…</td></tr>';
    try {
      const data = await apiJson(`/api/calendars/events?days=${encodeURIComponent(days)}&calendar_id=${encodeURIComponent(cid)}`);
      _calEventsLastRows = data.events || [];
      _renderCalendarEventsTable();
    } catch (err) {
      tbody.innerHTML = `<tr><td colspan="6" class="alert alert-err">${esc(err.message)}</td></tr>`;
    }
  };

  ws.loadCalendarsTab = async function loadCalendarsTab(sub = "sources") {
    await ws.loadCalendarsOverview();
    if (sub === "events") {
      await ws.loadCalendarEvents();
    }
  };

  async function saveCalendarSourceFromForm() {
    const btn = $("#btn-cal-src-save");
    const box = $("#cal-src-result");
    const stype = $("#cal-src-type")?.value || "google";
    const gSelVal = ($("#cal-src-google-id-select")?.value || "").trim();
    const gTxtVal = ($("#cal-src-google-id")?.value || "").trim();
    const payload = {
      calendar_id: $("#cal-src-id")?.value ? Number($("#cal-src-id").value) : null,
      name: ($("#cal-src-name")?.value || "").trim(),
      source_type: stype,
      category: $("#cal-src-category")?.value || "shared",
      owner_id: $("#cal-src-owner")?.value || "household",
      scope: $("#cal-src-scope")?.value || "HOUSEHOLD",
      access_mode: stype === "google" ? ($("#cal-src-access-mode")?.value || "read_write") : "read_only",
      is_work_busy: !!$("#cal-src-work-busy")?.checked,
      is_default_write: !!$("#cal-src-default-write")?.checked,
      enabled: !!$("#cal-src-enabled")?.checked,
      color: $("#cal-src-color")?.value || "#3b82f6",
      ics_url: stype === "ics" ? ($("#cal-src-ics-url")?.value || "").trim() : "",
      account_id: stype === "google" && $("#cal-src-account-id")?.value ? Number($("#cal-src-account-id").value) : null,
      google_calendar_id: stype === "google" ? (gTxtVal || gSelVal || "primary") : "",
    };
    if (!payload.name) {
      showToast("Podaj nazwę kalendarza", true);
      return;
    }
    if (btn) btn.disabled = true;
    try {
      const res = await apiJson("/api/calendars/source/save", { method: "POST", body: JSON.stringify(payload) });
      if (box) {
        box.innerHTML = `<div class="alert alert-ok">✅ Zapisano kalendarz <strong>${esc(res.calendar?.name)}</strong> (${esc(res.calendar?.source_type)} / ${esc(res.calendar?.access_mode)}).</div>`;
      }
      showToast(`💾 Zapisano kalendarz „${res.calendar?.name}”`);
      _resetCalSourceForm();
      await ws.loadCalendarsOverview();
    } catch (err) {
      if (box) box.innerHTML = `<div class="alert alert-err">${esc(err.message)}</div>`;
      showToast(err.message, true);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function discoverRemoteGoogleCalendars(accountId, { renderInAccounts = true } = {}) {
    const aid = Number(accountId || 0);
    if (!aid) {
      showToast("Wybierz podłączone konto Google", true);
      return;
    }
    const res = await apiJson(`/api/calendars/google/account/discover?account_id=${encodeURIComponent(aid)}`);
    const rlist = res.remote_calendars || [];
    // Always populate select in source form too
    const sel = $("#cal-src-google-id-select");
    if (sel) {
      sel.innerHTML =
        '<option value="">— wybierz wykryty kalendarz —</option>' +
        rlist
          .map(
            (rc) =>
              `<option value="${esc(rc.google_calendar_id)}" data-name="${esc(rc.summary)}" data-color="${esc(rc.background_color)}" data-can-write="${rc.can_write ? "1" : "0"}">${rc.primary ? "⭐ " : ""}${esc(rc.summary)} [${rc.can_write ? "R/W" : "R/O"}]</option>`
          )
          .join("");
    }
    if (!renderInAccounts) {
      showToast(`🔍 Pobrano ${rlist.length} kalendarzy z Google`);
      return;
    }
    const wrap = $("#cal-discovered-wrap");
    if (!wrap) return;
    wrap.classList.remove("hidden");
    const acc = res.account || {};
    wrap.innerHTML = `<div class="subcard" style="border-color:rgba(59,130,246,0.5)">
      <div class="card-header" style="margin-bottom:6px">
        <strong>🔍 Wykryte kalendarze na koncie: ${esc(acc.label || acc.email || `#${aid}`)} (${rlist.length})</strong>
        <button type="button" class="btn btn-ghost btn-xs" id="btn-cal-disc-close">✖</button>
      </div>
      ${rlist.length
        ? `<div class="kv-list">${rlist
            .map((rc) => {
              const attached = !!rc.attached_calendar_id;
              return `<div class="home-att-row" style="gap:8px;flex-wrap:wrap">
                <div>
                  <span style="display:inline-block;width:9px;height:9px;border-radius:50%;background:${esc(rc.background_color || "#3b82f6")};margin-right:4px"></span>
                  <strong>${esc(rc.summary)}</strong>
                  ${rc.primary ? '<span class="pill pill-blue">Główny</span>' : ""}
                  <span class="pill ${rc.can_write ? "pill-ok" : "pill-muted"}">${esc(rc.access_role)}</span>
                  ${attached ? '<span class="pill pill-ok">✅ Już podpięty</span>' : ""}
                  <div class="muted-note" style="font-size:11px"><code>${esc(rc.google_calendar_id)}</code> • ${esc(rc.timezone || "Europe/Warsaw")}</div>
                </div>
                <div class="btn-row" style="gap:4px">
                  ${rc.can_write ? `<button type="button" class="btn btn-primary btn-xs" data-cal-quick-attach="read_write" data-acc="${aid}" data-gid="${esc(rc.google_calendar_id)}" data-name="${esc(rc.summary)}" data-col="${esc(rc.background_color || "#3b82f6")}" data-tz="${esc(rc.timezone || "Europe/Warsaw")}">+ Podłącz R/W</button>` : ""}
                  <button type="button" class="btn btn-secondary btn-xs" data-cal-quick-attach="read_only" data-acc="${aid}" data-gid="${esc(rc.google_calendar_id)}" data-name="${esc(rc.summary)}" data-col="${esc(rc.background_color || "#3b82f6")}" data-tz="${esc(rc.timezone || "Europe/Warsaw")}">+ Podłącz R/O</button>
                </div>
              </div>`;
            })
            .join("")}</div>`
        : '<div class="muted-note">Brak widocznych kalendarzy. Jeśli to Service Account, udostępnij mu wybrane kalendarze w Google Calendar → Ustawienia i udostępnianie, a następnie kliknij ponownie „Wykryj kalendarze”.</div>'}
    </div>`;
  }

  async function initGoogleOAuthFromForm() {
    const btn = $("#btn-gcal-oauth-init");
    const box = $("#gcal-oauth-result");
    if (btn) btn.disabled = true;
    try {
      const res = await apiJson("/api/calendars/google/account/oauth/init", {
        method: "POST",
        body: JSON.stringify({
          label: ($("#gcal-oauth-label")?.value || "").trim() || "Konto Google",
          owner_id: $("#gcal-oauth-owner")?.value || "przemek",
          client_json: ($("#gcal-oauth-json")?.value || "").trim(),
          client_id: ($("#gcal-oauth-cid")?.value || "").trim(),
          client_secret: ($("#gcal-oauth-csec")?.value || "").trim(),
          redirect_uri: ($("#gcal-oauth-redir")?.value || "").trim(),
          read_write: !!$("#gcal-oauth-rw")?.checked,
        }),
      });
      if ($("#gcal-oauth-acc-id")) $("#gcal-oauth-acc-id").value = String(res.account?.account_id || "");
      if ($("#gcal-oauth-state")) $("#gcal-oauth-state").value = String(res.state || "");
      if ($("#gcal-oauth-link")) $("#gcal-oauth-link").href = res.auth_url;
      $("#gcal-oauth-step2")?.classList.remove("hidden");
      if (box) {
        box.innerHTML = '<div class="alert alert-info">✅ Link autoryzacji gotowy. Kliknij „Otwórz logowanie Google”, zaloguj się, a następnie wklej kod lub przekierowany adres URL powyżej.</div>';
      }
      await ws.loadCalendarsOverview();
    } catch (err) {
      if (box) box.innerHTML = `<div class="alert alert-err">${esc(err.message)}</div>`;
      showToast(err.message, true);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function completeGoogleOAuthFromForm() {
    const btn = $("#btn-gcal-oauth-complete");
    const box = $("#gcal-oauth-result");
    const code = ($("#gcal-oauth-code")?.value || "").trim();
    if (!code) {
      showToast("Wklej kod lub pełny URL przekierowania z Google", true);
      return;
    }
    if (btn) btn.disabled = true;
    try {
      const res = await apiJson("/api/calendars/google/account/oauth/complete", {
        method: "POST",
        body: JSON.stringify({
          account_id: Number($("#gcal-oauth-acc-id")?.value || 0) || null,
          state: ($("#gcal-oauth-state")?.value || "").trim(),
          code_or_url: code,
        }),
      });
      if ($("#gcal-oauth-code")) $("#gcal-oauth-code").value = "";
      $("#gcal-oauth-step2")?.classList.add("hidden");
      if (box) {
        box.innerHTML = `<div class="alert alert-ok">✅ Połączono konto Google <strong>${esc(res.account?.email || res.account?.label)}</strong>! Wykryto kalendarzy: <strong>${(res.remote_calendars || []).length}</strong>.</div>`;
      }
      showToast(`✅ Połączono konto Google (${res.account?.email || res.account?.label})`);
      await ws.loadCalendarsOverview();
      if (res.account?.account_id) {
        await discoverRemoteGoogleCalendars(res.account.account_id);
      }
    } catch (err) {
      if (box) box.innerHTML = `<div class="alert alert-err">${esc(err.message)}</div>`;
      showToast(err.message, true);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function saveGoogleServiceAccountFromForm() {
    const btn = $("#btn-gcal-sa-save");
    const box = $("#gcal-sa-result");
    const raw = ($("#gcal-sa-json")?.value || "").trim();
    if (!raw) {
      showToast("Wklej zawartość pliku JSON klucza Service Account", true);
      return;
    }
    if (btn) btn.disabled = true;
    if (box) box.innerHTML = '<div class="muted-note">⏳ Weryfikuję klucz RSA i pobieram token Google…</div>';
    try {
      const res = await apiJson("/api/calendars/google/account/service-account", {
        method: "POST",
        body: JSON.stringify({
          label: ($("#gcal-sa-label")?.value || "").trim(),
          owner_id: $("#gcal-sa-owner")?.value || "household",
          service_account_json: raw,
          read_write: !!$("#gcal-sa-rw")?.checked,
        }),
      });
      if ($("#gcal-sa-json")) $("#gcal-sa-json").value = "";
      if (box) {
        box.innerHTML = `<div class="alert alert-ok">✅ Połączono Service Account <code>${esc(res.service_email)}</code>! Udostępnij temu adresowi wybrane kalendarze w Google Calendar, a następnie kliknij „Wykryj kalendarze”.</div>`;
      }
      showToast(`✅ Połączono Service Account (${res.service_email})`);
      await ws.loadCalendarsOverview();
      if (res.account?.account_id) {
        await discoverRemoteGoogleCalendars(res.account.account_id);
      }
    } catch (err) {
      if (box) box.innerHTML = `<div class="alert alert-err">${esc(err.message)}</div>`;
      showToast(err.message, true);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function createCalendarEventFromForm(e) {
    e.preventDefault();
    const btn = $("#btn-cal-ev-create");
    const box = $("#cal-ev-create-result");
    const cid = Number($("#cal-ev-calendar")?.value || 0);
    if (!cid) {
      showToast("Najpierw podłącz kalendarz Google w trybie R/W", true);
      return;
    }
    const allDay = !!$("#cal-ev-allday")?.checked;
    const rawStart = ($("#cal-ev-start")?.value || "").trim();
    const rawEnd = ($("#cal-ev-end")?.value || "").trim();
    const payload = {
      calendar_id: cid,
      title: ($("#cal-ev-title")?.value || "").trim(),
      start: allDay ? rawStart.slice(0, 10) : rawStart,
      end: rawEnd ? (allDay ? rawEnd.slice(0, 10) : rawEnd) : "",
      location: ($("#cal-ev-location")?.value || "").trim(),
      description: ($("#cal-ev-desc")?.value || "").trim(),
      all_day: allDay,
    };
    if (btn) btn.disabled = true;
    try {
      const res = await apiJson("/api/calendars/events/create", { method: "POST", body: JSON.stringify(payload) });
      if (box) {
        box.innerHTML = `<div class="alert alert-ok">✅ Dodano „<strong>${esc(res.title)}</strong>” do kalendarza <strong>${esc(res.calendar_name)}</strong> (${esc(res.start)}). ${res.html_link ? `<a href="${esc(res.html_link)}" target="_blank" rel="noopener">Otwórz w Google Calendar →</a>` : ""}</div>`;
      }
      showToast(`📅 Dodano wydarzenie „${res.title}”`);
      if ($("#cal-ev-title")) $("#cal-ev-title").value = "";
      if ($("#cal-ev-location")) $("#cal-ev-location").value = "";
      if ($("#cal-ev-desc")) $("#cal-ev-desc").value = "";
      await ws.loadCalendarEvents();
    } catch (err) {
      if (box) box.innerHTML = `<div class="alert alert-err">${esc(err.message)}</div>`;
      showToast(err.message, true);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  // =========================================================================
  // EVENT WIRING
  // =========================================================================

  document.addEventListener("DOMContentLoaded", () => {
    // Restore Split-View Inspector preference
    try {
      if (localStorage.getItem("alfred_chat_inspector_open") === "1") {
        setChatInspectorOpen(true);
      }
    } catch {}

    // Person 360° drawer events
    $("#btn-p360-close")?.addEventListener("click", () => ws.closePerson360());
    $("#person-360-backdrop")?.addEventListener("click", (e) => {
      if (e.target === $("#person-360-backdrop")) ws.closePerson360();
    });
    $("#btn-p360-edit")?.addEventListener("click", () => {
      const pid = p360Data?.person?.person_id;
      if (!pid) return;
      ws.closePerson360();
      window.AlfredBridge?.openPersonModalById?.(pid);
    });
    $("#p360-tabs")?.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-p360-tab]");
      if (!btn) return;
      p360ActiveTab = btn.dataset.p360Tab || "profile";
      $$("#p360-tabs .subtab-btn").forEach((b) => b.classList.toggle("active", b === btn));
      renderPerson360Body();
    });
    $("#p360-body")?.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-p360-action]");
      if (!btn || !p360Data?.person) return;
      const pid = p360Data.person.person_id;
      const disp = p360Data.person.display_name || pid;
      const act = btn.dataset.p360Action;
      ws.closePerson360();
      if (act === "memory" && typeof openPersonMemory === "function") openPersonMemory(pid);
      else if (act === "kg" && typeof openPersonInKg === "function") openPersonInKg(pid);
      else if (act === "chat") {
        switchTab("chat");
        if ($("#chat-speaker")) $("#chat-speaker").value = pid;
      } else if (act === "voice" && typeof openVoiceprintModal === "function") {
        openVoiceprintModal(pid, disp);
      }
    });

    // Global delegated clicks for Person 360°, Undo Snapshots, Router Delete, Schedule Trigger, Chat Inspect & Replay
    document.body.addEventListener("click", (e) => {
      const p360Btn = e.target.closest("[data-open-person-360]");
      if (p360Btn) {
        e.preventDefault();
        ws.openPerson360(p360Btn.dataset.openPerson360);
        return;
      }
      const undoBtn = e.target.closest("[data-undo-snapshot]");
      if (undoBtn) {
        executeSafetyUndo(undoBtn.dataset.undoSnapshot).catch((err) => showToast(err.message, true));
        return;
      }
      const delRtBtn = e.target.closest("[data-del-router-ex]");
      if (delRtBtn) {
        const eid = Number(delRtBtn.dataset.delRouterEx);
        if (!confirm(`Usunąć przykład routera #${eid} i przeładować klasyfikator E5?`)) return;
        apiJson("/api/router/examples/delete", { method: "POST", body: JSON.stringify({ id: eid }) })
          .then((r) => {
            showToast(`🗑️ Usunięto przykład #${eid} (przeładowano ${r.reloaded_examples ?? 0} przykładów E5)`);
            return ws.loadRouterExamples();
          })
          .catch((err) => showToast(err.message, true));
        return;
      }
      const delSentLearnBtn = e.target.closest("[data-del-sent-learn]");
      if (delSentLearnBtn) {
        const eid = Number(delSentLearnBtn.dataset.delSentLearn);
        if (!confirm(`Usunąć przykład uczący sentymentu #${eid} i przeładować silnik?`)) return;
        apiJson("/api/sentiment/learning/delete", { method: "POST", body: JSON.stringify({ example_id: eid }) })
          .then((r) => {
            showToast(`🗑️ Usunięto przykład #${eid} (pozostało w pamięci: ${r.loaded_in_memory ?? 0})`);
            return ws.loadSentimentLearning();
          })
          .catch((err) => showToast(err.message, true));
        return;
      }
      const schedBtn = e.target.closest("[data-sched-trigger]");
      if (schedBtn) {
        const tid = schedBtn.dataset.schedTrigger;
        schedBtn.disabled = true;
        apiJson("/api/system/schedule/trigger", { method: "POST", body: JSON.stringify({ trigger_id: tid }) })
          .then((r) => {
            if (r && r.skipped) {
              showToast(`⏳ ${r.message || "Poprzednie zadanie jeszcze trwa — pominięto."}`, true);
            } else {
              showToast(`▶ Uruchomiono zadanie harmonogramu: ${tid}`);
            }
            return ws.loadSchedulePanel();
          })
          .catch((err) => showToast(err.message, true))
          .finally(() => { schedBtn.disabled = false; });
        return;
      }
      const inspBtn = e.target.closest("[data-chat-inspect-btn]");
      if (inspBtn) {
        const row = inspBtn.closest(".msg-row.alfred");
        if (row && row._alfredRes) {
          setChatInspectorOpen(true);
          renderInspectorForResult(row._alfredRes, row._alfredQuestion || "");
        }
        return;
      }
      const replBtn = e.target.closest("[data-chat-replay-btn]");
      if (replBtn) {
        const row = replBtn.closest(".msg-row.alfred");
        if (row) runChatReplayDiff(row._alfredQuestion || "", row._alfredRes || null);
        return;
      }
      const replQBtn = e.target.closest("[data-chat-replay-q]");
      if (replQBtn) {
        const userRow = replQBtn.closest(".msg-row.user");
        const nextAlf = userRow?.nextElementSibling?.classList?.contains("alfred") ? userRow.nextElementSibling : null;
        runChatReplayDiff(replQBtn.dataset.chatReplayQ, nextAlf?._alfredRes || null);
        return;
      }
      if (e.target.closest("#btn-replay-diff-dismiss")) {
        $("#chat-replay-diff-box")?.classList.add("hidden");
      }
      if (e.target.closest("#btn-cal-disc-close")) {
        $("#cal-discovered-wrap")?.classList.add("hidden");
        return;
      }
      const copyTxtBtn = e.target.closest("[data-cal-copy-text]");
      if (copyTxtBtn) {
        _copyText(copyTxtBtn.dataset.calCopyText || "", "📋 Skopiowano do schowka");
        return;
      }
      const calTestBtn = e.target.closest("[data-cal-test]");
      if (calTestBtn) {
        const cid = Number(calTestBtn.dataset.calTest);
        calTestBtn.disabled = true;
        apiJson("/api/calendars/source/test", { method: "POST", body: JSON.stringify({ calendar_id: cid }) })
          .then((r) => {
            const box = $("#cal-test-result");
            const prev = (r.preview || []).map((p) => `<li><strong>${esc(p.title)}</strong> — ${_fmtDateShort(p.start)}${p.location ? ` (${esc(p.location)})` : ""}</li>`).join("");
            if (box) {
              box.innerHTML = `<div class="alert alert-ok">✅ <strong>${esc(r.name)}</strong>: ${r.upcoming_count} nadchodzących wydarzeń (30d) w ${r.latency_ms} ms.${prev ? `<ul style="margin:6px 0 0 18px;font-size:12px">${prev}</ul>` : ""}</div>`;
            }
            return ws.loadCalendarsOverview();
          })
          .catch((err) => {
            const box = $("#cal-test-result");
            if (box) box.innerHTML = `<div class="alert alert-err">Błąd testu kalendarza: ${esc(err.message)}</div>`;
            showToast(err.message, true);
          })
          .finally(() => { calTestBtn.disabled = false; });
        return;
      }
      const calEditBtn = e.target.closest("[data-cal-edit]");
      if (calEditBtn) {
        const cid = Number(calEditBtn.dataset.calEdit);
        const item = (calOverviewCache?.calendars || []).find((x) => x.calendar_id === cid);
        if (item) {
          if ($("#cal-src-id")) $("#cal-src-id").value = String(item.calendar_id);
          if ($("#cal-src-form-title")) $("#cal-src-form-title").textContent = `✏️ Edytuj kalendarz: ${item.name}`;
          $("#btn-cal-src-cancel-edit")?.classList.remove("hidden");
          if ($("#cal-src-name")) $("#cal-src-name").value = item.name || "";
          if ($("#cal-src-type")) $("#cal-src-type").value = item.source_type || "ics";
          if ($("#cal-src-category")) $("#cal-src-category").value = item.category || "shared";
          if ($("#cal-src-owner")) $("#cal-src-owner").value = item.owner_id || "household";
          if ($("#cal-src-scope")) $("#cal-src-scope").value = item.scope || "HOUSEHOLD";
          if ($("#cal-src-color")) $("#cal-src-color").value = item.color || "#3b82f6";
          if ($("#cal-src-access-mode")) $("#cal-src-access-mode").value = item.access_mode || "read_only";
          if ($("#cal-src-account-id") && item.account_id) $("#cal-src-account-id").value = String(item.account_id);
          if ($("#cal-src-google-id")) $("#cal-src-google-id").value = item.google_calendar_id || "primary";
          if ($("#cal-src-ics-url")) $("#cal-src-ics-url").value = item.ics_url || "";
          if ($("#cal-src-work-busy")) $("#cal-src-work-busy").checked = !!item.is_work_busy;
          if ($("#cal-src-default-write")) $("#cal-src-default-write").checked = !!item.is_default_write;
          if ($("#cal-src-enabled")) $("#cal-src-enabled").checked = !!item.enabled;
          _syncCalSourceFormVisibility();
          $("#cal-source-form-card")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
        }
        return;
      }
      const calDefBtn = e.target.closest("[data-cal-set-default]");
      if (calDefBtn) {
        const cid = Number(calDefBtn.dataset.calSetDefault);
        const item = (calOverviewCache?.calendars || []).find((x) => x.calendar_id === cid);
        if (item) {
          apiJson("/api/calendars/source/save", {
            method: "POST",
            body: JSON.stringify({ ...item, is_default_write: !item.is_default_write }),
          })
            .then(() => {
              showToast(`⭐ Zaktualizowano domyślny kalendarz zapisu dla ${item.scope}`);
              return ws.loadCalendarsOverview();
            })
            .catch((err) => showToast(err.message, true));
        }
        return;
      }
      const calDelBtn = e.target.closest("[data-cal-del]");
      if (calDelBtn) {
        const cid = Number(calDelBtn.dataset.calDel);
        if (!confirm("Usunąć ten kalendarz z Alfreda? (Wydarzenia w Google Calendar pozostają nietknięte)")) return;
        apiJson("/api/calendars/source/delete", { method: "POST", body: JSON.stringify({ calendar_id: cid }) })
          .then(() => {
            showToast("🗑️ Usunięto kalendarz");
            return ws.loadCalendarsOverview();
          })
          .catch((err) => showToast(err.message, true));
        return;
      }
      const migBtn = e.target.closest("[data-cal-migrate-legacy]");
      if (migBtn) {
        const idx = Number(migBtn.dataset.calMigrateLegacy);
        const leg = (calOverviewCache?.legacy_ics_feeds || [])[idx];
        if (leg) {
          const cat = leg.is_work_busy ? "work" : (leg.scope.startsWith("PRIVATE:") ? "private" : "shared");
          const nm = leg.is_work_busy ? "Kalendarz służbowy (ICS)" : (leg.owner === "household" ? "Wspólny kalendarz (ICS)" : `Kalendarz ${leg.owner} (ICS)`);
          apiJson("/api/calendars/source/save", {
            method: "POST",
            body: JSON.stringify({
              name: nm,
              source_type: "ics",
              category: cat,
              owner_id: leg.owner || "household",
              scope: leg.scope || "HOUSEHOLD",
              access_mode: "read_only",
              is_work_busy: !!leg.is_work_busy,
              ics_url: leg.url,
              enabled: true,
            }),
          })
            .then(() => {
              showToast(`📥 Przeniesiono feed ICS „${nm}” do bazy kalendarzy`);
              return ws.loadCalendarsOverview();
            })
            .catch((err) => showToast(err.message, true));
        }
        return;
      }
      const discBtn = e.target.closest("[data-cal-discover]");
      if (discBtn) {
        discBtn.disabled = true;
        discoverRemoteGoogleCalendars(discBtn.dataset.calDiscover, { renderInAccounts: true })
          .catch((err) => showToast(err.message, true))
          .finally(() => { discBtn.disabled = false; });
        return;
      }
      const qaBtn = e.target.closest("[data-cal-quick-attach]");
      if (qaBtn) {
        const mode = qaBtn.dataset.calQuickAttach || "read_write";
        const nm = qaBtn.dataset.name || "Kalendarz Google";
        const low = nm.toLowerCase();
        const acc = (calOverviewCache?.accounts || []).find((a) => String(a.account_id) === String(qaBtn.dataset.acc));
        const otherAdults = (window.AlfredHousehold?.adultIds?.() || []).filter((id) => id !== (acc?.owner_id || ""));
        const isShared = otherAdults.some((id) => low.includes(id)) || low.includes("wspól") || low.includes("wspol") || low.includes("dom") || low.includes("rodzin");
        const isWork = low.includes("prac") || low.includes("work") || low.includes("służb") || low.includes("sluzb");
        const own = isShared ? "household" : (acc?.owner_id || window.AlfredAuth?.getCurrentUserId?.() || window.AlfredHousehold?.primaryAdultId?.() || "przemek");
        const cat = isWork ? "work" : (isShared ? "shared" : (own === "household" ? "shared" : "private"));
        const sc = cat === "shared" || own === "household" ? "HOUSEHOLD" : `PRIVATE:${own}`;
        qaBtn.disabled = true;
        apiJson("/api/calendars/source/save", {
          method: "POST",
          body: JSON.stringify({
            name: nm,
            source_type: "google",
            category: cat,
            owner_id: own,
            scope: sc,
            access_mode: mode,
            is_work_busy: isWork,
            is_default_write: mode === "read_write" && sc === "HOUSEHOLD",
            enabled: true,
            color: qaBtn.dataset.col || "#3b82f6",
            account_id: Number(qaBtn.dataset.acc),
            google_calendar_id: qaBtn.dataset.gid,
            timezone: qaBtn.dataset.tz || "Europe/Warsaw",
          }),
        })
          .then(() => {
            showToast(`✅ Podłączono kalendarz „${nm}” (${mode === "read_write" ? "R/W" : "R/O"})`);
            return ws.loadCalendarsOverview().then(() => discoverRemoteGoogleCalendars(qaBtn.dataset.acc));
          })
          .catch((err) => showToast(err.message, true))
          .finally(() => { qaBtn.disabled = false; });
        return;
      }
      const delAccBtn = e.target.closest("[data-cal-del-acc]");
      if (delAccBtn) {
        const aid = Number(delAccBtn.dataset.calDelAcc);
        if (!confirm("Odłączyć to konto Google oraz wszystkie podpięte z niego kalendarze?")) return;
        apiJson("/api/calendars/google/account/delete", { method: "POST", body: JSON.stringify({ account_id: aid }) })
          .then(() => {
            showToast("🗑️ Odłączono konto Google");
            $("#cal-discovered-wrap")?.classList.add("hidden");
            return ws.loadCalendarsOverview();
          })
          .catch((err) => showToast(err.message, true));
        return;
      }
      const delEvBtn = e.target.closest("[data-cal-del-ev]");
      if (delEvBtn) {
        const gevId = delEvBtn.dataset.calDelEv;
        const cid = Number(delEvBtn.dataset.calDelEvCid || 0);
        if (!confirm("Usunąć to wydarzenie z Google Calendar?")) return;
        apiJson("/api/calendars/events/delete", {
          method: "POST",
          body: JSON.stringify({ calendar_id: cid, google_event_id: gevId }),
        })
          .then(() => {
            showToast("🗑️ Usunięto wydarzenie z Google Calendar");
            return ws.loadCalendarEvents();
          })
          .catch((err) => showToast(err.message, true));
        return;
      }
    });

    // Split-View Chat Inspector buttons
    $("#btn-chat-toggle-inspector")?.addEventListener("click", () => {
      setChatInspectorOpen(!chatInspectorOpen);
      if (chatInspectorOpen && lastInspectedRow?._alfredRes) {
        renderInspectorForResult(lastInspectedRow._alfredRes, lastInspectedRow._alfredQuestion || "");
      }
    });
    $("#btn-chat-inspector-close")?.addEventListener("click", () => setChatInspectorOpen(false));

    // MCP controls
    $("#btn-mcp-refresh")?.addEventListener("click", () => ws.loadMcpPanel());
    $("#btn-mcp-save")?.addEventListener("click", () => saveMcpConfig({ rotateToken: false }).catch((e) => showToast(e.message, true)));
    $("#btn-mcp-rotate-token")?.addEventListener("click", () => {
      if (!confirm("Wygenerować nowy token Bearer MCP? Dotychczasowe połączenia klientów MCP będą wymagały aktualizacji tokenu.")) return;
      saveMcpConfig({ rotateToken: true }).catch((e) => showToast(e.message, true));
    });
    $("#btn-mcp-copy-token")?.addEventListener("click", () => _copyText(mcpCache?.token || "", "📋 Skopiowano pełny token Bearer MCP"));
    $("#btn-mcp-copy-json")?.addEventListener("click", () => _copyText($("#mcp-snippet-json")?.textContent || "", "📋 Skopiowano konfigurację JSON MCP"));
    $("#mcp-test-tool")?.addEventListener("change", () => {
      const t = $("#mcp-test-tool").value;
      if ($("#mcp-test-args")) $("#mcp-test-args").value = MCP_TOOL_SAMPLE_ARGS[t] || "{}";
    });
    $("#btn-mcp-test-run")?.addEventListener("click", () => runMcpToolTest());

    // A/B TTS Comparator
    $("#tts-ab-a-engine")?.addEventListener("change", () => populateAbVoiceSelect("#tts-ab-a-engine", "#tts-ab-a-voice"));
    $("#tts-ab-b-engine")?.addEventListener("change", () => populateAbVoiceSelect("#tts-ab-b-engine", "#tts-ab-b-voice"));
    $("#btn-tts-ab-run")?.addEventListener("click", () => runTtsAbCompare());
    initTtsAbSelectors();

    // Router E5 Examples Editor (explicit "Szukaj")
    $("#btn-router-ex-refresh")?.addEventListener("click", () => ws.loadRouterExamples());
    if (window.AlfredListKit?.wireExplicitSearchBar) {
      window.AlfredListKit.wireExplicitSearchBar({
        controls: ["#router-ex-q", "#router-ex-label"],
        button: "#btn-router-ex-search",
        target: "#router-ex-tbody",
        label: "⏳ Wyszukiwanie przykładów…",
        onSearch: () => ws.loadRouterExamples(),
      });
    } else {
      $("#btn-router-ex-search")?.addEventListener("click", () => ws.loadRouterExamples());
    }

    // Schedule, Live Model Slots & Priority Center
    $("#btn-schedule-refresh")?.addEventListener("click", () => ws.loadSchedulePanel());
    $("#btn-agents-refresh")?.addEventListener("click", () => ws.loadDomainAgentsPanel());
    $("#domain-agents-grid")?.addEventListener("click", async (e) => {
      const runBtn = e.target.closest("[data-agent-run]");
      if (runBtn) {
        const aname = runBtn.dataset.agentRun;
        runBtn.disabled = true;
        runBtn.textContent = "⏳ Pracuje…";
        try {
          const r = await apiJson("/api/agents/run", {
            method: "POST",
            body: JSON.stringify({ agent_name: aname, force: true }),
          });
          showToast(`🤖 ${aname}: ${r.summary || r.status || "OK"}`);
          await ws.loadDomainAgentsPanel();
        } catch (err) {
          showToast(err.message, true);
        } finally {
          runBtn.disabled = false;
        }
        return;
      }
      const togBtn = e.target.closest("[data-agent-toggle]");
      if (togBtn) {
        try {
          await apiJson("/api/agents/config", {
            method: "POST",
            body: JSON.stringify({ agent_name: togBtn.dataset.agentToggle, enabled: togBtn.dataset.agentNext === "1" }),
          });
          showToast("Zapisano stan agenta");
          await ws.loadDomainAgentsPanel();
        } catch (err) {
          showToast(err.message, true);
        }
      }
    });
    $("#domain-agents-grid")?.addEventListener("change", async (e) => {
      const sel = e.target.closest("[data-agent-interval]");
      if (!sel) return;
      try {
        await apiJson("/api/agents/config", {
          method: "POST",
          body: JSON.stringify({ agent_name: sel.dataset.agentInterval, interval_minutes: Number(sel.value || 30) }),
        });
        showToast(`⏱ Zapisano interwał (${sel.value} min)`);
      } catch (err) {
        showToast(err.message, true);
      }
    });
    $("#agent-proposals-list")?.addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-proposal-resolve]");
      if (!btn) return;
      btn.disabled = true;
      try {
        await apiJson("/api/agents/proposals/resolve", {
          method: "POST",
          body: JSON.stringify({ proposal_id: Number(btn.dataset.proposalResolve), action: btn.dataset.proposalAct }),
        });
        showToast(btn.dataset.proposalAct === "accept" ? "✅ Zatwierdzono i wykonano propozycję" : "✖ Odrzucono propozycję");
        await ws.loadDomainAgentsPanel();
      } catch (err) {
        showToast(err.message, true);
        btn.disabled = false;
      }
    });
    if (window.AlfredListKit?.wireExplicitSearchBar) {
      window.AlfredListKit.wireExplicitSearchBar({
        controls: ["#agent-prop-filter-agent", "#agent-prop-filter-kind", "#agent-prop-filter-scope"],
        button: "#btn-agent-prop-search",
        target: "#agent-proposals-list",
        label: "⏳ Filtrowanie propozycji…",
        onSearch: () => ws.renderAgentProposalsList(),
      });
    } else {
      $("#btn-agent-prop-search")?.addEventListener("click", () => ws.renderAgentProposalsList());
    }
    $("#btn-admin-jobs-refresh")?.addEventListener("click", () => _pollAdminJobsLiveOnce({ forceSlots: true }));
    $("#btn-admin-jobs-live-toggle")?.addEventListener("click", () => {
      _adminJobsLivePaused = !_adminJobsLivePaused;
      ws.syncScheduleLivePolling(activeTab, activeSubtabs?.system);
      if (!_adminJobsLivePaused) _pollAdminJobsLiveOnce({ forceSlots: true });
    });
    const applyJobsHistFilter = () => {
      _appliedJobsHistFilter = $("#admin-jobs-hist-filter")?.value || "all";
      _appliedJobsHistModel = $("#admin-jobs-hist-model")?.value || "all";
      _adminJobsLastSig = "";
      if (_adminJobsLastPayload) ws.renderAdminJobsDashboard(_adminJobsLastPayload);
    };
    if (window.AlfredListKit?.wireExplicitSearchBar) {
      window.AlfredListKit.wireExplicitSearchBar({
        controls: ["#admin-jobs-hist-filter", "#admin-jobs-hist-model"],
        button: "#btn-admin-jobs-hist-search",
        target: "#admin-recent-jobs-tbody",
        label: "⏳ Filtrowanie historii…",
        onSearch: applyJobsHistFilter,
      });
    } else {
      $("#btn-admin-jobs-hist-search")?.addEventListener("click", applyJobsHistFilter);
    }

    // Knowledge Inbox Hygiene Rules
    $("#btn-hygiene-save")?.addEventListener("click", () => saveHygieneRules().catch((e) => showToast(e.message, true)));
    $("#btn-hygiene-preview")?.addEventListener("click", () => runHygieneRules(true).catch((e) => showToast(e.message, true)));
    $("#btn-hygiene-run")?.addEventListener("click", () => {
      if (!confirm("Zastosować reguły higieny do niepotwierdzonych faktów L3? Przed zmianą powstanie automatyczny punkt Undo.")) return;
      runHygieneRules(false).catch((e) => showToast(e.message, true));
    });

    // Safety Undo Snapshots
    $("#btn-safety-undo-refresh")?.addEventListener("click", () => ws.loadSafetySnapshots());

    // Sentiment Export & Print
    $("#btn-sent-export-md")?.addEventListener("click", exportSentimentMarkdown);
    $("#btn-sent-print")?.addEventListener("click", () => window.print());

    // Global STT Models Configuration
    $("#btn-stt-cfg-refresh")?.addEventListener("click", () => ws.loadSttConfig());
    $("#btn-stt-cfg-save")?.addEventListener("click", () => saveSttConfig());

    // Sentiment Adaptive Learning
    $("#btn-sent-learn-refresh")?.addEventListener("click", () => ws.loadSentimentLearning());
    $("#btn-sent-learn-sync")?.addEventListener("click", () => syncSentimentLearningOverrides());
    $("#btn-sent-learn-add")?.addEventListener("click", () => addSentimentLearningExample());
    $("#btn-sent-learn-test")?.addEventListener("click", () => testSentimentLearning());
    $("#sent-learn-test-q")?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        testSentimentLearning();
      }
    });
    if (window.AlfredListKit?.wireExplicitSearchBar) {
      window.AlfredListKit.wireExplicitSearchBar({
        controls: ["#sent-learn-q", "#sent-learn-filter-lbl"],
        button: "#btn-sent-learn-search",
        target: "#sent-learn-tbody",
        label: "⏳ Wyszukiwanie przykładów…",
        onSearch: () => ws.loadSentimentLearning(),
      });
    } else {
      $("#btn-sent-learn-search")?.addEventListener("click", () => ws.loadSentimentLearning());
    }

    // Multi-Calendar Integrations (Google Calendar R/W + ICS)
    $("#btn-cals-refresh")?.addEventListener("click", () => ws.loadCalendarsTab(activeSubtabs.calendars || "sources"));
    $("#cal-src-type")?.addEventListener("change", _syncCalSourceFormVisibility);
    $("#cal-src-access-mode")?.addEventListener("change", _syncCalSourceFormVisibility);
    $("#cal-src-category")?.addEventListener("change", _syncCalScopeDefaults);
    $("#cal-src-owner")?.addEventListener("change", () => {
      const cat = $("#cal-src-category")?.value || "shared";
      const o = $("#cal-src-owner")?.value || "household";
      if (cat === "private" || cat === "work") {
        if ($("#cal-src-scope")) $("#cal-src-scope").value = o === "household" ? "HOUSEHOLD" : `PRIVATE:${o}`;
      }
    });
    $("#btn-cal-src-cancel-edit")?.addEventListener("click", _resetCalSourceForm);
    $("#btn-cal-src-save")?.addEventListener("click", () => saveCalendarSourceFromForm());
    $("#btn-cal-src-fetch-remote")?.addEventListener("click", () =>
      discoverRemoteGoogleCalendars($("#cal-src-account-id")?.value, { renderInAccounts: false }).catch((err) => showToast(err.message, true))
    );
    $("#cal-src-google-id-select")?.addEventListener("change", (ev) => {
      const opt = ev.target.selectedOptions?.[0];
      if (!opt || !opt.value) return;
      if ($("#cal-src-google-id")) $("#cal-src-google-id").value = opt.value;
      if ($("#cal-src-name") && !$("#cal-src-name").value.trim() && opt.dataset.name) {
        $("#cal-src-name").value = opt.dataset.name;
      }
      if ($("#cal-src-color") && opt.dataset.color) $("#cal-src-color").value = opt.dataset.color;
      if ($("#cal-src-access-mode")) {
        $("#cal-src-access-mode").value = opt.dataset.canWrite === "1" ? "read_write" : "read_only";
      }
      _syncCalSourceFormVisibility();
    });
    $("#btn-cal-src-test-ics")?.addEventListener("click", () => {
      const url = ($("#cal-src-ics-url")?.value || "").trim();
      const box = $("#cal-src-result");
      if (!url) {
        showToast("Wklej adres URL pliku .ics", true);
        return;
      }
      if (box) box.innerHTML = '<div class="muted-note">⏳ Testuję połączenie i parsuję .ics…</div>';
      apiJson("/api/calendars/source/test", {
        method: "POST",
        body: JSON.stringify({ ics_url: url, is_work_busy: !!$("#cal-src-work-busy")?.checked }),
      })
        .then((r) => {
          const prev = (r.preview || []).map((p) => `<li><strong>${esc(p.title)}</strong> — ${_fmtDateShort(p.start)}</li>`).join("");
          if (box) {
            box.innerHTML = `<div class="alert alert-ok">✅ Feed .ics działa! Sparsowano ${r.total_parsed} wydarzeń (${r.upcoming_count} nadchodzących) w ${r.latency_ms} ms.${prev ? `<ul style="margin:6px 0 0 18px;font-size:12px">${prev}</ul>` : ""}</div>`;
          }
        })
        .catch((err) => {
          if (box) box.innerHTML = `<div class="alert alert-err">Błąd testu .ics: ${esc(err.message)}</div>`;
        });
    });
    $("#gcal-oauth-redir")?.addEventListener("input", () => {
      if ($("#gcal-oauth-redir")) $("#gcal-oauth-redir").dataset.userEdited = "1";
    });
    $("#btn-gcal-copy-redir")?.addEventListener("click", () =>
      _copyText($("#gcal-oauth-redir")?.value || "", "📋 Skopiowano Redirect URI")
    );
    $("#btn-gcal-oauth-init")?.addEventListener("click", () => initGoogleOAuthFromForm());
    $("#btn-gcal-oauth-complete")?.addEventListener("click", () => completeGoogleOAuthFromForm());
    $("#btn-gcal-sa-save")?.addEventListener("click", () => saveGoogleServiceAccountFromForm());
    $("#cal-ev-create-form")?.addEventListener("submit", createCalendarEventFromForm);
    $("#btn-cal-ev-refresh")?.addEventListener("click", () => ws.loadCalendarEvents());
    if (window.AlfredListKit?.wireExplicitSearchBar) {
      window.AlfredListKit.wireExplicitSearchBar({
        controls: ["#cal-ev-filter-cal", "#cal-ev-filter-days", "#cal-ev-filter-bucket", "#cal-ev-filter-person"],
        button: "#btn-cal-ev-search",
        target: "#cal-events-tbody",
        label: "⏳ Ładowanie wydarzeń…",
        onSearch: () => ws.loadCalendarEvents(),
      });
    } else {
      $("#btn-cal-ev-search")?.addEventListener("click", () => ws.loadCalendarEvents());
    }
    _syncCalSourceFormVisibility();

    // KG Timeline Date Filter & Ego-Graph Isolation (explicit "Szukaj")
    $("#kg-days-slider")?.addEventListener("input", () => {
      const days = Number($("#kg-days-slider").value || 0);
      if ($("#kg-days-slider-lbl")) {
        $("#kg-days-slider-lbl").textContent = days > 0 ? `Ostatnie ${days} dni` : "Cała historia";
      }
      if (days > 0) {
        if ($("#kg-date-from")) $("#kg-date-from").value = "";
        if ($("#kg-date-to")) $("#kg-date-to").value = "";
      }
      $("#btn-kg-time-search")?.classList.add("btn-search-dirty");
    });
    const kgTimeSearchBar = window.AlfredListKit?.wireExplicitSearchBar
      ? window.AlfredListKit.wireExplicitSearchBar({
          controls: ["#kg-date-from", "#kg-date-to", "#kg-ego-isolate", "#kg-ego-hops"],
          button: "#btn-kg-time-search",
          target: "#kg-workspace",
          label: "⏳ Filtrowanie Grafu…",
          onSearch: _applyKgFiltersNow,
        })
      : { clearDirty: () => {} };
    if (!window.AlfredListKit?.wireExplicitSearchBar) {
      $("#btn-kg-time-search")?.addEventListener("click", _applyKgFiltersNow);
    }
    $("#btn-kg-reset")?.addEventListener("click", () => {
      if ($("#kg-date-from")) $("#kg-date-from").value = "";
      if ($("#kg-date-to")) $("#kg-date-to").value = "";
      if ($("#kg-days-slider")) $("#kg-days-slider").value = "0";
      if ($("#kg-days-slider-lbl")) $("#kg-days-slider-lbl").textContent = "Cała historia";
      if ($("#kg-ego-isolate")) $("#kg-ego-isolate").checked = false;
      if ($("#kg-ego-pill")) $("#kg-ego-pill").classList.add("hidden");
      kgTimeSearchBar.clearDirty();
    });
  });

  ws.getCalendarOverview = () => calOverviewCache;
  window.AlfredWorkspace = ws;
})();
