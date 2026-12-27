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
  };

  function _fmtDateShort(iso) {
    if (!iso) return "—";
    try {
      const d = new Date(iso);
      if (Number.isNaN(d.getTime())) return String(iso);
      return d.toLocaleString("pl-PL", {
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
  // 5. QUEUE, CRON SCHEDULE & PRIORITY LEASES CENTER
  // =========================================================================

  ws.loadSchedulePanel = async function loadSchedulePanel() {
    const tbody = $("#schedule-tbody");
    if (!tbody) return;
    try {
      const data = await apiJson("/api/system/schedule");
      const prio = data.priority || {};
      const banner = $("#schedule-priority-banner");
      if (banner) {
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

      const scheds = data.schedules || [];
      tbody.innerHTML = scheds
        .map((s) => {
          const lr = s.last_run;
          const lastHtml = lr
            ? `<span class="pill ${lr.status === "ok" || lr.status === "completed" ? "pill-ok" : "pill-warn"}">${esc(lr.status || "?")}</span> <span class="muted-note">${_fmtDateShort(lr.finished_at || lr.started_at)}</span>`
            : '<span class="muted-note">—</span>';
          const actHtml = s.trigger_id
            ? `<button type="button" class="btn btn-secondary btn-xs" data-sched-trigger="${esc(s.trigger_id)}">▶ Uruchom teraz</button>`
            : '<span class="muted-note">auto</span>';
          return `<tr>
            <td><strong>${esc(s.name)}</strong> ${s.enabled ? "" : '<span class="pill pill-muted">WYŁ.</span>'}</td>
            <td><code>${esc(s.cron)}</code></td>
            <td><span class="pill pill-muted">${esc(s.priority)}</span><div class="muted-note mt-4">${esc(s.model)}</div></td>
            <td>${s.next_run ? _fmtDateShort(s.next_run) : '<span class="muted-note">wyłączone</span>'}</td>
            <td>${lastHtml}</td>
            <td>${actHtml}</td>
          </tr>`;
        })
        .join("");

      const jobsBox = $("#schedule-active-jobs-list");
      const aj = data.active_jobs || {};
      if (jobsBox) {
        const running = aj.items || [];
        const recent = aj.recent || [];
        const parts = [];
        if (running.length) {
          parts.push(`<div class="kv-key"><strong>⚙️ Aktywne teraz (${running.length}):</strong></div>`);
          for (const j of running) {
            parts.push(`<div class="home-att-row">
              <div><strong>${esc(j.label)}</strong> <span class="pill pill-blue">${esc(j.source || "system")}</span><div class="muted-note">${esc(j.detail || "")}</div></div>
              <span class="pill pill-warn">W trakcie…</span>
            </div>`);
          }
        }
        if (recent.length) {
          parts.push(`<div class="kv-key mt-8"><strong>🕒 Ostatnio zakończone (${recent.length}):</strong></div>`);
          for (const j of recent.slice(0, 12)) {
            parts.push(`<div class="home-att-row">
              <div><strong>${esc(j.label)}</strong> <span class="muted-note">(${esc(j.source || "system")})</span><div class="muted-note">${esc(j.detail || "")}</div></div>
              <span class="pill ${j.status === "error" ? "pill-err" : "pill-ok"}">${esc(j.status || "ok")}</span>
            </div>`);
          }
        }
        jobsBox.innerHTML = parts.length ? parts.join("") : '<div class="muted-note">✅ Brak aktywnych zadań w tle.</div>';
      }
    } catch (err) {
      tbody.innerHTML = `<tr><td colspan="6" class="alert alert-err">${esc(err.message)}</td></tr>`;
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
      ws.loadSttConfig();
    } else if (tab === "sentiment" && sub === "settings") {
      ws.loadSentimentLearning();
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
          .then(() => {
            showToast(`▶ Uruchomiono zadanie harmonogramu: ${tid}`);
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

    // Router E5 Examples Editor
    $("#btn-router-ex-refresh")?.addEventListener("click", () => ws.loadRouterExamples());
    let rtTimer = null;
    $("#router-ex-q")?.addEventListener("input", () => {
      if (rtTimer) clearTimeout(rtTimer);
      rtTimer = setTimeout(() => ws.loadRouterExamples(), 220);
    });
    $("#router-ex-label")?.addEventListener("change", () => ws.loadRouterExamples());

    // Schedule & Priority Center
    $("#btn-schedule-refresh")?.addEventListener("click", () => ws.loadSchedulePanel());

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
    let sentLearnTimer = null;
    $("#sent-learn-q")?.addEventListener("input", () => {
      if (sentLearnTimer) clearTimeout(sentLearnTimer);
      sentLearnTimer = setTimeout(() => ws.loadSentimentLearning(), 220);
    });
    $("#sent-learn-filter-lbl")?.addEventListener("change", () => ws.loadSentimentLearning());

    // KG Timeline Date Filter & Ego-Graph Isolation
    $("#kg-date-from")?.addEventListener("change", _applyKgFiltersNow);
    $("#kg-date-to")?.addEventListener("change", _applyKgFiltersNow);
    $("#kg-days-slider")?.addEventListener("input", () => {
      const days = Number($("#kg-days-slider").value || 0);
      if ($("#kg-days-slider-lbl")) {
        $("#kg-days-slider-lbl").textContent = days > 0 ? `Ostatnie ${days} dni` : "Cała historia";
      }
      if (days > 0) {
        if ($("#kg-date-from")) $("#kg-date-from").value = "";
        if ($("#kg-date-to")) $("#kg-date-to").value = "";
      }
      _applyKgFiltersNow();
    });
    $("#kg-ego-isolate")?.addEventListener("change", _applyKgFiltersNow);
    $("#kg-ego-hops")?.addEventListener("change", _applyKgFiltersNow);
    $("#btn-kg-reset")?.addEventListener("click", () => {
      if ($("#kg-date-from")) $("#kg-date-from").value = "";
      if ($("#kg-date-to")) $("#kg-date-to").value = "";
      if ($("#kg-days-slider")) $("#kg-days-slider").value = "0";
      if ($("#kg-days-slider-lbl")) $("#kg-days-slider-lbl").textContent = "Cała historia";
      if ($("#kg-ego-isolate")) $("#kg-ego-isolate").checked = false;
      if ($("#kg-ego-pill")) $("#kg-ego-pill").classList.add("hidden");
    });
  });

  window.AlfredWorkspace = ws;
})();
