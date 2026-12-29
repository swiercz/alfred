/* Alfred Admin Console Extensions (20 Power-User & Ops Features)
 * Loaded after app.js; uses shared helpers ($, $$, esc, apiJson, fmtTime,
 * showToast, switchTab, audioQueue, scopePillHtml, personLinkPillHtml,
 * openMediaLightbox, dockerLogsRawCache, etc.) cleanly via window.AlfredExt.
 */

(function () {
  "use strict";

  const ext = {};
  let pendingBackupSnapshot = null;
  let timelineCache = null;
  let timelineActiveKind = "all";
  let currentThreadCtx = null;
  let matchSuggestionsCache = [];

  // -------------------------------------------------------------------------
  // 0A. Live Sidebar Badges (grouped sidebar counters)
  // -------------------------------------------------------------------------
  ext.renderSidebarBadges = function renderSidebarBadges(badges) {
    if (!badges || typeof badges !== "object") return;
    const setBadge = (id, count, { alertText = null } = {}) => {
      const el = $(id);
      if (!el) return;
      const n = Number(count || 0);
      if (n > 0) {
        el.textContent = alertText ? alertText(n) : (n > 99 ? "99+" : String(n));
        el.classList.remove("hidden");
      } else {
        el.classList.add("hidden");
      }
    };
    if ("proactive" in badges) setBadge("#nav-badge-proactive", badges.proactive);
    if ("shopping" in badges) setBadge("#nav-badge-shopping", badges.shopping);
    if ("memory" in badges) setBadge("#nav-badge-memory", badges.memory);
    if ("biometrics" in badges || "persons" in badges) {
      const combined = Number(badges.biometrics || 0) + Number(badges.persons || 0);
      setBadge("#nav-badge-biometrics", combined);
    }
    if ("bridges_down" in badges) setBadge("#nav-badge-bridges", badges.bridges_down, { alertText: (n) => `!${n}` });
  };

  // -------------------------------------------------------------------------
  // 0. Executive Homepage / Pulpit (Default View + Logo Click)
  // -------------------------------------------------------------------------
  ext.loadHomeTab = async function loadHomeTab() {
    const kpiWrap = $("#home-kpi-cards");
    if (!kpiWrap) return;
    try {
      const d = await apiJson("/api/home");
      if (d.header) updateLiveStatusPill(d.header);
      if (d.sidebar_badges) ext.renderSidebarBadges(d.sidebar_badges);
      if (typeof d.debug_mode === "boolean") setDebugModeUI(d.debug_mode);

      // Greeting + live context strip (personalized for logged-in resident)
      const hr = new Date().getHours();
      const greet = hr < 12 ? "Dzień dobry" : (hr < 18 ? "Cześć" : "Dobry wieczór");
      const curName = window.AlfredAuth?.getCurrentUserName?.() || "";
      const dateStr = new Date().toLocaleDateString("pl-PL", { weekday: "long", day: "numeric", month: "long", year: "numeric" });
      if ($("#home-greeting")) {
        $("#home-greeting").textContent = `${greet}${curName ? ", " + curName : ""}! Dziś jest ${dateStr}`;
      }

      const pres = d.presence || {};
      const tts = d.tts || {};
      const aud = d.audit || {};
      const ctxPills = $("#home-context-pills");
      if (ctxPills) {
        ctxPills.innerHTML = [
          `<span class="pill ${pres.override ? "pill-warn" : "pill-ok"}">🏠 ${esc(pres.house_mode || "FAMILY")}${pres.override ? " (nadpisane)" : ""}</span>`,
          `<span class="pill ${pres.ha_house_mode && pres.ha_house_mode !== "day" ? "pill-warn" : "pill-muted"}">HA: ${esc(pres.ha_house_mode || "day")}</span>`,
          tts.engine ? `<span class="pill pill-purple">🔊 ${esc(tts.engine)}:${esc(tts.voice || "")} (${Number(tts.speed || 1).toFixed(2)}×)</span>` : "",
          `<span class="pill pill-ok">🛡️ Lokalnie 24h: ${aud.local_pct_24h ?? 100}%</span>`,
          `<span class="pill pill-muted">⚡ Pulpit w ${d.elapsed_ms ?? 0} ms</span>`,
        ]
          .filter(Boolean)
          .join("");
      }

      // 4 Executive KPI Cards
      const hdr = d.header || {};
      const llms = hdr.llms || {};
      const bLbl = llms.bocian?.ok ? (llms.bocian.busy ? "⚙️" : "OK") : "OFF";
      const gLbl = llms.gemma?.ok ? (llms.gemma.busy ? "⚙️" : "OK") : "OFF";
      const mem = d.memory || {};
      const inb = d.inbox_counts || {};
      const bio = d.biometrics || {};
      const br = d.bridges_health || {};
      const brUp = Object.values(br).filter((x) => x?.status === "ok").length;
      const brTot = Object.keys(br).length;

      kpiWrap.innerHTML = [
        {
          tab: "system/telemetry",
          title: "🤖 System i Modele LLM",
          val: `${hdr.containers_running ?? 0}/${hdr.containers_total ?? 0}`,
          meta: [`Bocian: <strong>${bLbl}</strong>`, `Gemma: <strong>${gLbl}</strong>`, `AudioGW: <strong>${d.gateway_ok ? "OK" : "OFF"}</strong>`],
        },
        {
          tab: "memory/inbox",
          title: "🧠 Pamięć i Wiedza",
          val: `${mem.l3_total ?? 0} <span class="kpi-unit">L3</span> • ${mem.l2_total ?? 0} <span class="kpi-unit">L2</span>`,
          meta: [`L1: <strong>${mem.l1_total ?? 0}</strong>`, `KG: <strong>${mem.kg_entities ?? 0}/${mem.kg_relations ?? 0}</strong>`, inb.unconfirmed_l3 ? `Do zatw.: <strong>${inb.unconfirmed_l3}</strong>` : ""],
        },
        {
          tab: "bridges/accounts",
          title: "📱 Komunikatory i Czaty",
          val: `${(mem.messages_total ?? 0).toLocaleString("pl-PL")} <span class="kpi-unit">wiad.</span>`,
          meta: [`Mostki: <strong>${brUp}/${brTot} OK</strong>`, `Czeka L2: <strong>${inb.uncompressed_chats ?? 0}</strong>`, `Streszcz.: <strong>${mem.digests_total ?? 0}</strong>`],
        },
        {
          tab: "persons/voiceprints",
          title: "👥 Ludzie i Biometria",
          val: `${bio.enrolled_count ?? 0} <span class="kpi-unit">wzorc.</span>`,
          meta: [`Próbki WAV: <strong>${bio.wav_samples ?? 0}</strong>`, `Osoba#: <strong>${bio.unknown_clusters ?? 0}</strong>`, `Post factum: <strong>${bio.unassigned_inbox_clips ?? 0}</strong>`],
        },
      ]
        .map(
          (c) => `<div class="kpi-card kpi-clickable" data-home-nav="${esc(c.tab)}" title="Kliknij, aby przejść do zakładki">
            <div class="kpi-title">${c.title}</div>
            <div class="kpi-value">${c.val}</div>
            <div class="kpi-sub"><div class="kpi-meta-list">${c.meta.filter(Boolean).map((m) => `<span class="kpi-meta-item">${m}</span>`).join("")}</div></div>
          </div>`
        )
        .join("");

      // Highlight active HA mode chip on homepage
      $$("[data-home-ha-mode]").forEach((ch) => {
        const isOn = ch.dataset.homeHaMode === (pres.ha_house_mode || "day");
        ch.classList.toggle("btn-primary", isOn);
      });

      // Proactive policy + upcoming + action digests
      const pro = d.proactive || {};
      const pol = pro.policy || {};
      const polEl = $("#home-proactive-policy");
      if (polEl) {
        polEl.innerHTML = `<div class="alert ${pol.allow_voice ? "alert-ok" : "alert-info"}" style="padding:8px 11px;font-size:12.2px">
          ${pol.allow_voice ? "🔊 Głos w mieszkaniu: <strong>AKTYWNY</strong>" : "💬 Tryb cichy / prywatny: powiadomienia idą automatycznie na <strong>Signal 1:1</strong>"}
          ${pol.fallback_label ? ` • ${esc(pol.fallback_label)}` : ""}
        </div>`;
      }

      const upList = $("#home-upcoming-list");
      const upcoming = pro.upcoming || [];
      if (upList) {
        const descTiming = (it) =>
          window.AlfredBridge?.describeCalendarTimingClient
            ? window.AlfredBridge.describeCalendarTimingClient(it)
            : {
                day_bucket: it.day_bucket || "",
                relative_label: it.relative_label || "",
                date_short: it.date_short || (typeof fmtDateOnly === "function" ? fmtDateOnly(String(it.start || "").slice(0, 10)) : String(it.start || "").slice(0, 10)),
                time_label: it.time_label || it.start_hhmm || "—",
              };
        const dayPill = (it) =>
          window.AlfredBridge?.calendarDayPillHtml
            ? window.AlfredBridge.calendarDayPillHtml(it)
            : (it.relative_label ? `<span class="pill pill-blue cal-day-pill">${esc(it.relative_label)}</span>` : "");
        upList.innerHTML = upcoming.length
          ? upcoming
              .map((it) => {
                const t = descTiming(it);
                const leave = it.all_day
                  ? '<span class="pill pill-muted">📅 Cały dzień</span>'
                  : (!it.is_online && (it.travel_minutes || 0) > 0 && it.leave_hhmm
                      ? `<span class="pill pill-warn">🚗 Wyjście ${esc(it.leave_hhmm)} (${it.travel_minutes}m)</span>`
                      : '<span class="pill pill-muted">💻 Online / 0m</span>');
                const whoPill = it.concerns_label
                  ? ` <span class="pill pill-purple" style="font-size:10px;padding:1px 6px" title="${esc(it.concerns_reason || "")}">👤 ${esc(it.concerns_label)}</span>`
                  : "";
                return `<div class="home-att-row">
                  <div>
                    <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-bottom:2px">
                      ${dayPill(it)}
                      <span class="muted-note" style="font-weight:600">${esc(t.date_short)} • ${esc(t.time_label)}</span>
                      ${whoPill}
                    </div>
                    <div><strong>${esc(it.title)}</strong></div>
                    ${it.location ? `<div class="muted-note">📍 ${esc(it.location)}</div>` : ""}
                  </div>
                  ${leave}
                </div>`;
              })
              .join("")
          : '<div class="muted-note">✅ Brak nadchodzących spotkań lub przypomnień w najbliższych dniach.</div>';
      }

      const digList = $("#home-digests-list");
      const digests = pro.action_digests || [];
      if (digList) {
        digList.innerHTML = digests.length
          ? `<div class="kv-key" style="font-weight:700;margin-bottom:2px">📌 Aktywne sprawy z czatów na dziś (${digests.length}):</div>` +
            digests
              .map(
                (dg) => `<div class="home-att-row">
                  <div style="flex:1;min-width:180px"><strong>[${esc(dg.chat_name)}]</strong> ${esc(String(dg.summary || "").slice(0, 120))}</div>
                  <button type="button" class="btn btn-secondary btn-xs" data-home-digest-done="${dg.id}" title="Oznacz jako zrobione">✓ Zrobione</button>
                </div>`
              )
              .join("")
          : "";
      }

      // Attention / Action Items + Gemini 24h Quota Mini Strip
      const attList = $("#home-attention-list");
      const att = d.attention || [];
      if (attList) {
        attList.innerHTML = att.length
          ? att
              .map(
                (a) => `<div class="home-att-row sev-${esc(a.severity || "blue")}">
                  <div style="flex:1;min-width:180px">
                    <strong>${a.icon || "•"} ${esc(a.title)}</strong>
                    <div class="muted-note">${esc(a.detail || "")}</div>
                  </div>
                  <button type="button" class="btn btn-secondary btn-xs" data-home-att-tab="${esc(a.tab || "overview")}" data-home-att-subtab="${esc(a.subtab || "")}">${esc(a.action || "Otwórz")} →</button>
                </div>`
              )
              .join("")
          : '<div class="alert alert-ok">✅ Wszystko działa stabilnie — brak zaległych zadań i alertów.</div>';
      }

      const qStrip = $("#home-quota-strip");
      const gq = d.gemini_quota || {};
      if (qStrip) {
        const topModels = (gq.models || []).slice(0, 3);
        qStrip.innerHTML =
          `<div class="kv-key" style="font-weight:700;margin-bottom:6px">☁️ Limity Gemini Free Tier (24 h: ${gq.total_calls_24h ?? 0} zapytań):</div>` +
          `<div class="kv-list">` +
          topModels
            .map((m) => {
              const pct = Math.min(100, Number(m.rpd_pct || 0));
              const cls = m.cooldown ? "is-err" : (pct >= 80 ? "is-err" : (pct >= 50 ? "is-warn" : "is-ok"));
              return `<div class="meter-row">
                <div class="meter-head"><code>${esc(m.model)}</code><span class="muted-note">RPD <strong>${m.rpd_used}/${m.rpd_limit}</strong> • RPM ${m.rpm_used}/${m.rpm_limit}</span></div>
                <div class="meter-track"><div class="meter-fill ${cls}" style="width:${Math.max(m.rpd_used > 0 ? 3 : 0, pct)}%"></div></div>
              </div>`;
            })
            .join("") +
          `</div>`;
      }

      // Zones Mini Strip + Recent Activity
      const zWrap = $("#home-zones-strip");
      if (zWrap) {
        zWrap.innerHTML = (d.zones || [])
          .map(
            (z) => `<div class="home-zone-mini ${z.private_mode ? "is-private" : ""}">
              <div><strong>📍 ${esc(z.zone)}</strong><div class="muted-note">RAM L1: ${z.redis_l1_entries}</div></div>
              <div class="btn-row">
                <button type="button" class="btn btn-secondary btn-xs" data-zone-test-tts="${esc(z.zone)}" title="Testuj komunikat głosowy w strefie">🔊</button>
                <button type="button" class="btn btn-secondary btn-xs" data-zone-toggle-priv="${esc(z.zone)}" data-zone-priv-next="${z.private_mode ? "0" : "1"}" title="Przełącz tryb prywatny strefy">${z.private_mode ? "🔕" : "🎙️"}</button>
              </div>
            </div>`
          )
          .join("");
      }

      const actList = $("#home-activity-list");
      const acts = d.recent_activity || [];
      if (actList) {
        actList.innerHTML = acts.length
          ? `<div class="kv-key" style="font-weight:700;margin-bottom:2px">🕒 Ostatnia aktywność (L2 &amp; Czaty):</div>` +
            acts
              .map((a) => {
                const icon = a.kind === "l2" ? "🧵" : "💬";
                const btn = a.kind === "message"
                  ? `<button type="button" class="btn btn-secondary btn-xs" data-open-chat-thread="${esc(a.platform)}" data-chat-id="${esc(a.chat_id || "")}" data-chat-name="${esc(a.chat_name || "")}">💬 Wątek</button>`
                  : `<button type="button" class="btn btn-secondary btn-xs" data-home-nav="memory/browser">🧠 L2</button>`;
                return `<div class="home-att-row">
                  <div style="flex:1;min-width:170px">
                    <span>${icon} ${esc(a.title)}</span>
                    <div class="muted-note">${fmtTime(a.ts)} • ${esc(a.kind === "l2" ? a.zone : a.platform)}</div>
                  </div>
                  ${btn}
                </div>`;
              })
              .join("")
          : '<div class="muted-note">Brak ostatniej aktywności do wyświetlenia.</div>';
      }

      // 7d Mood + Decision Triage Card (replaces static Launchpad)
      const moodBody = $("#home-mood-card-body");
      const s7 = d.sentiment_7d || {};
      if (moodBody) {
        const thTotal = Number(s7.threads_total ?? s7.threads_count ?? 0);
        if (thTotal > 0) {
          const avg = Number(s7.avg_score || 0);
          const avgSign = avg >= 0 ? "+" : "";
          const badgeCls = avg >= 0.15 ? "pill-ok" : (avg <= -0.15 ? "pill-err" : "pill-blue");
          const moodEmoji = s7.atmosphere_emoji || (avg >= 0.15 ? "😊" : (avg <= -0.15 ? "😟" : "🙂"));
          const posPct = Math.round(Number(s7.positive_pct || 0));
          const negPct = Math.round(Number(s7.negative_pct || 0));
          const neuPct = Math.max(0, 100 - posPct - negPct);
          moodBody.innerHTML = `
            <div class="dbg-pills">
              <span class="pill ${badgeCls}">${esc(moodEmoji)} ${esc(s7.atmosphere_label || "Nastrój 7d")}: <strong>${avgSign}${avg.toFixed(2)}</strong>${s7.mood_index != null ? ` (${Math.round(Number(s7.mood_index))}/100)` : ""}</span>
              <span class="pill pill-muted">🧵 ${thTotal} wątków</span>
              <span class="pill pill-ok">👍 ${posPct}%</span>
              <span class="pill pill-muted">😐 ${neuPct}%</span>
              <span class="pill ${negPct >= 25 ? "pill-warn" : "pill-muted"}">👎 ${negPct}%</span>
            </div>
            <div class="meter-track mt-8" style="display:flex;overflow:hidden;height:8px">
              <div style="width:${posPct}%;background:#22c55e"></div>
              <div style="width:${neuPct}%;background:#64748b"></div>
              <div style="width:${negPct}%;background:#ef4444"></div>
            </div>
            ${s7.headline ? `<div class="muted-note mt-8" style="line-height:1.45">${esc(s7.headline)}</div>` : ""}`;
        } else {
          moodBody.innerHTML = `<div class="muted-note">Brak ocenionych wątków z ostatnich 7 dni — uruchom backfill lub analizę w sekcji <button type="button" class="btn btn-secondary btn-xs" data-home-nav="sentiment/dashboard">💚 Analiza sentymentu</button>.</div>`;
        }
      }
      const tri = $("#home-triage-strip");
      if (tri) {
        const mcpInfo = d.mcp || {};
        const undoCnt = Number(d.undo_snapshots_count || 0);
        const pills = [
          `<button type="button" class="pill ${inb.unconfirmed_l3 ? "pill-warn" : "pill-ok"} pill-link" data-home-nav="memory/inbox">📬 Fakty L3 do przeglądu: <strong>${inb.unconfirmed_l3 ?? 0}</strong></button>`,
          `<button type="button" class="pill ${(bio.unknown_clusters || 0) > 0 ? "pill-warn" : "pill-muted"} pill-link" data-home-nav="persons/clusters">🔎 Nieznani Osoba#: <strong>${bio.unknown_clusters ?? 0}</strong></button>`,
          `<button type="button" class="pill ${mcpInfo.enabled ? "pill-ok" : "pill-muted"} pill-link" data-home-nav="system/models">🔌 MCP: <strong>${mcpInfo.enabled ? (mcpInfo.read_only ? "AKTYWNY (RO)" : "AKTYWNY") : "OFF"}</strong></button>`,
          `<button type="button" class="pill ${undoCnt > 0 ? "pill-blue" : "pill-muted"} pill-link" data-home-nav="system/config">↩️ Punkty Undo: <strong>${undoCnt}</strong></button>`,
          `<button type="button" class="pill pill-purple pill-link" data-home-nav="system/jobs">⏱️ Harmonogram Cron</button>`,
        ];
        tri.innerHTML = pills.join("");
      }
    } catch (err) {
      kpiWrap.innerHTML = `<div class="alert alert-err" style="grid-column:1 / -1">Błąd ładowania pulpitu: ${esc(err.message)}</div>`;
    }
  };

  // -------------------------------------------------------------------------
  // 1. Global Background Jobs Tray + Shared Model Slot Visualizers
  // -------------------------------------------------------------------------
  const JOBS_MODAL_CLEARED_KEY = "alfred_jobs_modal_cleared_ts";

  ext._getJobsModalClearedTs = function getJobsModalClearedTs() {
    try {
      const v = Number(localStorage.getItem(JOBS_MODAL_CLEARED_KEY) || "0");
      return Number.isFinite(v) && v > 0 ? v : 0;
    } catch {
      return 0;
    }
  };

  ext._clearJobsModalCompleted = function clearJobsModalCompleted() {
    const aj = ext._lastActiveJobs || {};
    const rec = Array.isArray(aj.recent) ? aj.recent : [];
    const maxFinished = rec.reduce((mx, r) => Math.max(mx, Number(r.finished_ts || 0)), 0);
    const serverTs = Number(aj.server_ts || 0);
    const cutoff = Math.max(maxFinished, serverTs, Date.now() / 1000);
    try {
      localStorage.setItem(JOBS_MODAL_CLEARED_KEY, String(cutoff));
    } catch {}
    ext.renderJobsTray(ext._lastActiveJobs, { forceRender: true });
  };

  ext._restoreJobsModalCompleted = function restoreJobsModalCompleted() {
    try {
      localStorage.removeItem(JOBS_MODAL_CLEARED_KEY);
    } catch {}
    ext.renderJobsTray(ext._lastActiveJobs, { forceRender: true });
  };

  ext._jobsFmtElapsed = function jobsFmtElapsed(sec) {
    const s = Number(sec);
    if (!Number.isFinite(s) || s < 0) return "—";
    if (s < 60) return `${s.toFixed(1)} s`;
    const m = Math.floor(s / 60);
    const rem = Math.round(s % 60);
    if (m < 60) return `${m}m ${rem}s`;
    const h = Math.floor(m / 60);
    return `${h}h ${m % 60}m`;
  };

  ext._jobsFmtEta = function jobsFmtEta(etaS) {
    const s = Number(etaS);
    if (!Number.isFinite(s) || s <= 0) return "";
    if (s < 60) return `ETA ~${Math.max(1, Math.round(s))} s`;
    const m = Math.floor(s / 60);
    const rem = Math.round(s % 60);
    if (m < 60) return `ETA ~${m}m ${rem}s`;
    const h = Math.floor(m / 60);
    return `ETA ~${h}h ${m % 60}m`;
  };

  ext._jobsFmtRate = function jobsFmtRate(ratePerSec, unit) {
    const r = Number(ratePerSec);
    if (!Number.isFinite(r) || r <= 0) return "";
    const u = String(unit || "elem.").trim();
    if (r >= 0.2) {
      return `${r >= 10 ? r.toFixed(1) : r.toFixed(2)} ${u}/s`;
    }
    const perMin = r * 60;
    return `${perMin >= 10 ? perMin.toFixed(1) : perMin.toFixed(2)} ${u}/min`;
  };

  ext._jobsSrcTag = function jobsSrcTag(src) {
    if (!src) return "";
    const map = {
      "admin-ui": "Panel",
      orchestrator: "Harmonogram",
      "audio-gateway": "AudioGW",
      llm: "LLM",
      hps: "HPS",
    };
    return `<span class="jobs-src-tag">${esc(map[src] || src)}</span>`;
  };

  ext._jobsModelBadge = function jobsModelBadge(model, modelKey) {
    const mk = String(modelKey || "cpu").toLowerCase();
    const lbl = String(model || "System / PG").trim();
    const icoMap = {
      bocian: "⚡",
      gemma: "🧠",
      "qwen-flash": "🌌",
      embedder: "📐",
      stt: "🎙️",
      gemini: "☁️",
      cpu: "⚙️",
    };
    const ico = icoMap[mk] || "⚙️";
    return `<span class="jobs-model-pill is-${esc(mk)}" title="Przypisany model / potok: ${esc(lbl)}">${ico} ${esc(lbl)}</span>`;
  };

  ext._renderModelSlotsVisual = function renderModelSlotsVisual(models, { compact = false } = {}) {
    const list = Array.isArray(models) ? models : [];
    if (!list.length) return "";
    const filtered = compact
      ? list.filter((m) => m.kind === "llm" || m.busy || (Array.isArray(m.assigned_jobs) && m.assigned_jobs.length > 0))
      : list;
    return filtered
      .map((m) => {
        const mk = String(m.key || "cpu");
        const slots = Array.isArray(m.slots) ? m.slots : [];
        const tot = Number(m.slots_total || slots.length || 1);
        const bsy = Number(m.slots_busy || 0);
        const st = String(m.status || "offline");
        const isBusy = !!m.busy || bsy > 0;
        const isOff = !m.online && st !== "loading";
        const stPill =
          st === "processing" || isBusy
            ? `<span class="pill pill-warn">⚡ ${bsy}/${tot} zajęty</span>`
            : st === "loading"
            ? `<span class="pill pill-purple">⏳ Ładowanie</span>`
            : m.online
            ? `<span class="pill pill-ok">✓ ${bsy}/${tot} wolny</span>`
            : `<span class="pill pill-muted">⏸ ${st === "stopped" ? "STOP" : "OFF"}</span>`;

        const ctxLabel = m.n_ctx ? `${Math.round(Number(m.n_ctx) / 1024) || m.n_ctx}${Number(m.n_ctx) >= 1024 ? "k ctx" : " ctx"}` : "";
        const tokLbl = m.tok_s ? `<span class="pill pill-blue">${Number(m.tok_s).toFixed(1)} tok/s</span>` : "";

        const cellsHtml = slots
          .map((s) => {
            const sst = String(s.state || (s.busy ? "processing" : (m.online ? "idle" : "offline")));
            const cCls =
              sst === "prefill"
                ? "is-prefill"
                : s.busy || sst === "processing"
                ? "is-busy"
                : sst === "loading"
                ? "is-loading"
                : sst === "idle"
                ? "is-free"
                : "is-offline";
            const stateTxt =
              sst === "prefill"
                ? "PREFILL"
                : s.busy || sst === "processing"
                ? "PRACUJE"
                : sst === "loading"
                ? "ŁADUJE"
                : sst === "idle"
                ? "WOLNY"
                : "STOP";
            const nDec = Number(s.n_decoded || 0);
            const mTok = Number(s.max_tokens || 0);
            const tokPart =
              s.busy && nDec > 0
                ? `${nDec}${mTok > 0 ? `/${mTok}` : ""} tok${s.tok_s ? ` • ${Number(s.tok_s).toFixed(1)} t/s` : ""}`
                : s.busy && s.note
                ? String(s.note)
                : !compact && s.n_ctx
                ? `ctx ${Math.round(Number(s.n_ctx) / 1024) || s.n_ctx}${Number(s.n_ctx) >= 1024 ? "k" : ""}`
                : "";
            const miniBar =
              s.busy && s.progress_pct != null
                ? `<div class="job-prog-track" style="height:4px;margin-top:2px"><div class="job-prog-fill is-warn" style="width:${Math.min(100, Math.max(4, Number(s.progress_pct)))}%"></div></div>`
                : s.busy
                ? `<div class="job-prog-track" style="height:4px;margin-top:2px"><div class="job-prog-fill is-indeterminate"></div></div>`
                : "";
            return `<div class="llm-slot-cell ${cCls} ${compact ? "is-compact" : ""}" title="Slot #${esc(s.id)} • ${esc(stateTxt)}${tokPart ? ` • ${esc(tokPart)}` : ""}">
              <div class="llm-slot-cell-top">
                <span>S${esc(s.id)}</span>
                <span>${esc(stateTxt)}</span>
              </div>
              ${tokPart ? `<div class="muted-note" style="font-size:10px;line-height:1.25">${esc(tokPart)}</div>` : ""}
              ${miniBar}
            </div>`;
          })
          .join("");

        const assigned = Array.isArray(m.assigned_jobs) ? m.assigned_jobs : [];
        const assignedHtml = assigned.length
          ? `<div class="llm-slot-assigned">${assigned
              .map((aj) => {
                const pTxt =
                  aj.progress_pct != null
                    ? `${Number(aj.progress_pct).toFixed(0)}%`
                    : aj.done != null
                    ? `${aj.done}${aj.total ? `/${aj.total}` : ""} ${aj.unit || ""}`.trim()
                    : "";
                const rTxt = ext._jobsFmtRate(aj.rate_per_sec, aj.unit);
                const meta = [pTxt, rTxt, aj.elapsed_s != null ? ext._jobsFmtElapsed(aj.elapsed_s) : ""].filter(Boolean).join(" • ");
                return `<div class="llm-slot-job-chip">
                  <span style="min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">↳ <strong>${esc(aj.label)}</strong></span>
                  ${meta ? `<span class="muted-note" style="white-space:nowrap">${esc(meta)}</span>` : ""}
                </div>`;
              })
              .join("")}</div>`
          : !compact
          ? `<div class="muted-note" style="font-size:11px">${m.online ? "Brak przypisanych zadań — sloty gotowe." : esc(m.note || "Kontener zatrzymany.")}</div>`
          : "";

        return `<div class="llm-slot-card ${compact ? "is-compact" : ""} ${isBusy ? "is-busy" : ""} is-${esc(mk)} ${isOff ? "is-offline" : ""}">
          <div class="llm-slot-head">
            <div style="min-width:0">
              <div class="jobs-item-title">${ext._jobsModelBadge(m.name, mk)} ${tokLbl}</div>
              ${!compact ? `<div class="muted-note" style="font-size:11px;margin-top:2px">${esc(m.role || "")}${m.numa ? ` • ${esc(m.numa)}` : ""}${ctxLabel ? ` • ${esc(ctxLabel)}` : ""}</div>` : ""}
            </div>
            ${stPill}
          </div>
          <div class="llm-slot-cells">${cellsHtml}</div>
          ${assignedHtml}
        </div>`;
      })
      .join("");
  };

  ext.cancelBackgroundJob = async function cancelBackgroundJob({ jobId = "", kind = "", cancelAll = false, btnEl = null } = {}) {
    if (btnEl) {
      btnEl.disabled = true;
      btnEl.textContent = "⏹️ Zatrzymywanie…";
    }
    try {
      const data = await apiJson("/api/jobs/cancel", {
        method: "POST",
        body: JSON.stringify({
          job_id: jobId || "",
          kind: kind || "",
          cancel_all: !!cancelAll,
        }),
      });
      showToast(data.message || "⏹️ Wysłano żądanie zatrzymania zadania");
      if (data.active_jobs) {
        ext.renderJobsTray(data.active_jobs, { forceRender: true });
        window.AlfredWorkspace?.renderAdminJobsDashboard?.(data.active_jobs);
      }
      if (typeof syncJobsFastPolling === "function") {
        syncJobsFastPolling(Number(data.active_jobs?.count || 0), { boost: true });
      }
      if (kind === "dreaming" && typeof loadDreamingStatus === "function") {
        loadDreamingStatus().catch(() => {});
      } else if (kind === "backfill" && typeof loadBackfillStatus === "function") {
        loadBackfillStatus().catch(() => {});
      } else if (kind === "sentiment" && typeof loadSentimentBackfillStatus === "function") {
        loadSentimentBackfillStatus().catch(() => {});
      }
      return data;
    } catch (err) {
      if (btnEl) {
        btnEl.disabled = false;
        btnEl.textContent = "⏹ Zatrzymaj";
      }
      showToast(err.message || "Nie udało się zatrzymać zadania", true);
      throw err;
    }
  };

  ext.renderJobsTray = function renderJobsTray(activeJobs, { forceRender = false } = {}) {
    ext._lastActiveJobs = activeJobs || null;
    const pill = $("#jobs-tray-pill");
    const pop = $("#jobs-tray-pop");
    const tray = $("#jobs-tray");
    if (!pill || !pop) return;
    const items = activeJobs?.items || [];
    const recentAll = activeJobs?.recent || [];
    const models = activeJobs?.models || [];
    const cnt = items.length;

    const busyLlmSlots = models
      .filter((m) => m.kind === "llm")
      .reduce((acc, m) => acc + Number(m.slots_busy || 0), 0);
    const totalLlmSlots = models
      .filter((m) => m.kind === "llm" && m.online)
      .reduce((acc, m) => acc + Number(m.slots_total || 0), 0);

    const slotHint = totalLlmSlots > 0 && busyLlmSlots > 0 ? ` • ${busyLlmSlots}/${totalLlmSlots} slot` : "";
    const nextTxt = cnt > 0 ? `⚙️ ${cnt} w tle${slotHint}` : "✓ 0 w tle";
    const nextCls = cnt > 0 ? "pill pill-blue jobs-pill-busy" : "pill pill-muted";
    if (pill.textContent !== nextTxt) pill.textContent = nextTxt;
    if (pill.className !== nextCls) pill.className = nextCls;

    // Skip rebuilding popover DOM while the <details> tray is closed (huge win during 3-4s background polling)
    if (tray && !tray.open && !forceRender) return;

    // Preserve scroll position across live background refreshes
    const prevBody = pop.querySelector(".jobs-pop-body");
    const prevScrollTop = prevBody ? prevBody.scrollTop : 0;

    // Client-side modal-only cutoff for completed jobs (NEVER removes anything from Administration!)
    const clearedTs = ext._getJobsModalClearedTs();
    const recentVisible = recentAll.filter((r) => Number(r.finished_ts || 0) > clearedTs);
    const hiddenRecentCount = Math.max(0, recentAll.length - recentVisible.length);

    const cancellableActive = items.filter((j) => j.cancellable !== false && !j.cancel_requested && j.status !== "cancelling");
    const headHtml = `<div class="jobs-pop-head">
      <div class="jobs-pop-head-top">
        <div class="jobs-pop-head-title">
          <span>⚙️ Zadania i sloty modeli</span>
          <span class="pill ${cnt > 0 ? "pill-blue" : "pill-muted"}">${cnt} akt.</span>
        </div>
        <button type="button" class="modal-close-x jobs-pop-close" data-jobs-modal-close="1" aria-label="Zamknij okno zadań w tle" title="Zamknij (Esc)">×</button>
      </div>
      <div class="jobs-pop-head-actions">
        ${cancellableActive.length > 1 ? `<button type="button" class="btn btn-danger btn-xs" data-jobs-cancel-all="1" title="Zatrzymaj wszystkie aktywne zadania w tle">⏹ Zatrzymaj wszystkie</button>` : ""}
        ${recentVisible.length > 0 ? `<button type="button" class="btn btn-secondary btn-xs" data-jobs-modal-clear="1" title="Ukryj zakończone zadania tylko w tym oknie (pełna historia zostaje w Administracji)">🧹 Wyczyść wykonane</button>` : ""}
        <button type="button" class="btn btn-secondary btn-xs" data-job-jump-tab="system" data-job-jump-subtab="jobs" title="Otwórz pełny panel Administracji z postępem i historią 24 h">📊 Administracja →</button>
      </div>
    </div>`;

    const slotsHtml = models.length
      ? `<div class="jobs-sec-hdr"><span>🧠 Zajętość slotów LLM</span><span class="muted-note" style="text-transform:none;font-weight:500">${busyLlmSlots}/${totalLlmSlots || 0} slotów LLM zajętych</span></div>
         <div class="llm-slots-strip">${ext._renderModelSlotsVisual(models, { compact: true })}</div>`
      : "";

    const activeHtml = cnt > 0
      ? `<div class="jobs-sec-hdr mt-4"><span>⚙️ Aktywne teraz (${cnt})</span></div>` +
        items
          .map((j) => {
            const isCancelling = !!(j.cancel_requested || j.status === "cancelling");
            const sevCls = isCancelling || j.severity === "warn" ? "pill-warn" : (j.severity === "purple" ? "pill-purple" : "pill-blue");
            const pct = j.progress_pct != null ? Math.min(100, Math.max(0, Number(j.progress_pct))) : null;
            const countTxt = j.done != null ? `${j.done}${j.total ? ` / ${j.total}` : ""} ${j.unit || ""}`.trim() : "";
            const rateTxt = j.extra_rate_label || ext._jobsFmtRate(j.rate_per_sec, j.unit);
            const etaTxt = ext._jobsFmtEta(j.eta_s);
            const elTxt = j.elapsed_s != null ? ext._jobsFmtElapsed(j.elapsed_s) : "";
            const metrics = [
              pct != null ? `<strong>${pct.toFixed(0)}%</strong>` : "",
              countTxt ? esc(countTxt) : "",
              rateTxt ? `⚡ ${esc(rateTxt)}` : "",
              etaTxt ? esc(etaTxt) : "",
              elTxt ? `⏱ ${esc(elTxt)}` : "",
            ].filter(Boolean);
            const barHtml = `<div class="job-prog-wrap">
              <div class="job-prog-track"><div class="job-prog-fill ${j.status === "paused" || isCancelling ? "is-warn" : ""} ${pct == null ? "is-indeterminate" : ""}" style="width:${pct != null ? Math.max(4, pct) : 38}%"></div></div>
              ${metrics.length ? `<div class="job-metrics-row">${metrics.join("<span>•</span>")}</div>` : ""}
            </div>`;
            const stopHtml = j.cancellable === false
              ? ""
              : (isCancelling
                ? `<span class="pill pill-warn" style="font-size:10.5px">⏹️ Zatrzymywanie…</span>`
                : `<button type="button" class="btn btn-danger btn-xs" data-job-cancel-id="${esc(j.id)}" data-job-cancel-kind="${esc(j.kind || "")}" title="Zatrzymaj / anuluj to zadanie w tle">⏹ Zatrzymaj</button>`);
            return `<div class="jobs-tray-item is-running ${isCancelling ? "is-cancelling" : ""}" role="button" tabindex="0" data-job-jump-tab="${esc(j.tab || "system")}" data-job-jump-subtab="${esc(j.subtab || "jobs")}">
              <div style="min-width:0;flex:1">
                <div class="jobs-item-title"><strong>${esc(j.label)}</strong> ${ext._jobsModelBadge(j.model, j.model_key)} ${ext._jobsSrcTag(j.source)}</div>
                <div class="muted-note">${esc(j.raw_detail || j.detail || "")}</div>
                ${barHtml}
              </div>
              <div class="jobs-item-actions">
                ${stopHtml}
                <span class="pill ${sevCls}" title="Przejdź do sekcji">→</span>
              </div>
            </div>`;
          })
          .join("")
      : '<div class="muted-note" style="padding:4px 2px">✅ Brak aktywnych zadań w tle (Dreaming, Backfill, Raport AI, Embeddingi, Pass 2 STT).</div>';

    let recentHtml = "";
    if (recentVisible.length) {
      recentHtml =
        `<div class="jobs-sec-hdr mt-4"><span>🕒 Ostatnio zakończone (${recentVisible.length})</span></div>` +
        recentVisible
          .map((r) => {
            const st = String(r.status || "done");
            const isErr = st === "error";
            const isCanc = st === "cancelled" || st === "preempted";
            const ico = isErr ? "❌" : (isCanc ? "⏹️" : "✅");
            const badgeCls = isErr ? "pill-err" : (isCanc ? "pill-warn" : "pill-muted");
            const badgeTxt = isErr ? "Błąd" : (st === "preempted" ? "Ustąpiło" : (isCanc ? "Anulowano" : "Gotowe"));
            const elTxt = r.elapsed_s != null ? ext._jobsFmtElapsed(r.elapsed_s) : "";
            const rateTxt = ext._jobsFmtRate(r.rate_per_sec, r.unit);
            const detParts = [r.detail || "", rateTxt ? `⚡ ${rateTxt}` : "", elTxt].filter(Boolean).join(" • ");
            return `<button type="button" class="jobs-tray-item is-recent ${isErr ? "is-err" : (isCanc ? "is-cancelled" : "")}" data-job-jump-tab="${esc(r.tab || "system")}" data-job-jump-subtab="${esc(r.subtab || "jobs")}">
              <div style="min-width:0;flex:1">
                <div class="jobs-item-title"><span>${ico} <strong>${esc(r.label)}</strong></span> ${ext._jobsModelBadge(r.model, r.model_key)} ${ext._jobsSrcTag(r.source)}</div>
                <div class="muted-note">${esc(detParts)}</div>
              </div>
              <span class="pill ${badgeCls}">${badgeTxt}</span>
            </button>`;
          })
          .join("");
    } else if (hiddenRecentCount > 0) {
      recentHtml = `<div class="muted-note" style="font-size:11px;padding:4px 2px">🧹 Wyczyszczono ${hiddenRecentCount} zakończonych zadań z tego podglądu (pełna historia nadal w <strong>Administracji</strong>).</div>`;
    }

    const footHtml = hiddenRecentCount > 0
      ? `<div class="jobs-pop-foot">
          <span>Ukryto w modalu: ${hiddenRecentCount} (w Administracji: ${recentAll.length})</span>
          <button type="button" class="btn btn-secondary btn-xs" data-jobs-modal-restore="1">👁️ Pokaż ukryte</button>
        </div>`
      : "";

    const nextHtml = `${headHtml}<div class="jobs-pop-body">${slotsHtml}${activeHtml}${recentHtml}</div>${footHtml}`;
    if (pop._lastJobsHtml === nextHtml && !forceRender) return;
    pop._lastJobsHtml = nextHtml;
    pop.innerHTML = nextHtml;
    const nextBody = pop.querySelector(".jobs-pop-body");
    if (nextBody && prevScrollTop > 0) {
      nextBody.scrollTop = prevScrollTop;
    }
  };

  // -------------------------------------------------------------------------
  // 2. Newton Hardware Telemetry + 24h Latencies + Gemini Free Tier Quota
  // -------------------------------------------------------------------------
  ext.loadSystemTelemetry = async function loadSystemTelemetry() {
    const cWrap = $("#telemetry-containers-list");
    const lBar = $("#telemetry-latencies-bar");
    const qWrap = $("#gemini-quota-list");
    if (!cWrap && !qWrap) return;
    try {
      const data = await apiJson("/api/system/telemetry");
      // 24h latency summary pills
      if (lBar) {
        const lat = data.latencies_24h || {};
        const fmtLat = (lbl, obj) =>
          obj && obj.count > 0
            ? `<span class="pill pill-blue" title="Próbek 24h: ${obj.count}, avg: ${obj.avg_ms} ms, p95: ${obj.p95_ms} ms">${lbl}: <strong>p50 ${obj.p50_ms} ms</strong> (p95 ${obj.p95_ms} ms)</span>`
            : `<span class="pill pill-muted">${lbl}: brak danych 24h</span>`;
        lBar.innerHTML = [
          `<span class="pill pill-ok">RAM kontenerów: <strong>${(Number(data.total_ram_mib || 0) / 1024).toFixed(1)} GiB</strong></span>`,
          fmtLat("Bocian TTFT", lat.bocian_ttft),
          fmtLat("Gemini TTFT", lat.gemini_ttft),
          fmtLat("TTS", lat.tts),
        ].join("");
      }

      // Container CPU/RAM/NUMA bars
      if (cWrap) {
        const rows = data.containers || [];
        cWrap.innerHTML = rows.length
          ? rows
              .map((c) => {
                const memGib = c.mem_mib != null ? (c.mem_mib >= 1024 ? `${(c.mem_mib / 1024).toFixed(2)} GiB` : `${Math.round(c.mem_mib)} MiB`) : "—";
                const cpuStr = c.cpu_pct != null ? `CPU ${c.cpu_pct}%` : "CPU —";
                const pct = c.mem_pct != null ? Math.min(100, c.mem_pct) : 0;
                const fillCls = pct >= 85 ? "is-err" : (pct >= 65 ? "is-warn" : "is-ok");
                return `<div class="meter-row">
                  <div class="meter-head">
                    <span><strong>${esc(c.service)}</strong> <span class="muted-note">• ${esc(c.numa_hint || "")}</span></span>
                    <span class="muted-note"><code>${esc(cpuStr)}</code> • <strong>${esc(memGib)}</strong></span>
                  </div>
                  <div class="meter-track"><div class="meter-fill ${fillCls}" style="width:${Math.max(2, pct)}%"></div></div>
                </div>`;
              })
              .join("")
          : '<div class="muted-note">Brak statystyk Docker (sprawdź dostęp do docker.sock).</div>';
      }

      // Gemini Free Tier Quota tracker
      const gq = data.gemini_quota || {};
      const totPill = $("#gemini-quota-total-pill");
      if (totPill) totPill.textContent = `${gq.total_calls_24h ?? 0} zapytań / 24h`;
      if (qWrap) {
        const models = gq.models || [];
        qWrap.innerHTML = models.length
          ? models
              .map((m) => {
                const pct = Math.min(100, Number(m.rpd_pct || 0));
                const cls = m.cooldown ? "is-err" : (pct >= 80 ? "is-err" : (pct >= 50 ? "is-warn" : "is-ok"));
                const cdBadge = m.cooldown
                  ? `<span class="pill pill-err">⏳ Cooldown ${m.cooldown.ttl_s}s (${esc(m.cooldown.reason)})</span>`
                  : `<span class="pill pill-ok">OK</span>`;
                return `<div class="meter-row">
                  <div class="meter-head">
                    <span><code>${esc(m.model)}</code> ${cdBadge}</span>
                    <span class="muted-note">RPD: <strong>${m.rpd_used}/${m.rpd_limit}</strong> • RPM: ${m.rpm_used}/${m.rpm_limit} • Tok 24h: ${(m.tokens_24h || 0).toLocaleString("pl-PL")}</span>
                  </div>
                  <div class="meter-track"><div class="meter-fill ${cls}" style="width:${Math.max(m.rpd_used > 0 ? 3 : 0, pct)}%"></div></div>
                </div>`;
              })
              .join("")
          : '<div class="muted-note">Brak skonfigurowanych modeli Gemini.</div>';
      }
    } catch (err) {
      if (cWrap) cWrap.innerHTML = `<div class="muted-note">Błąd telemetrii: ${esc(err.message)}</div>`;
    }
  };

  // -------------------------------------------------------------------------
  // 3. HPS Presence Panel with Timed Overrides
  // -------------------------------------------------------------------------
  ext.loadPresenceStatus = async function loadPresenceStatus() {
    const pill = $("#hps-live-mode-pill");
    const box = $("#hps-override-status");
    if (!pill && !box) return;
    try {
      const st = await apiJson("/api/presence/status");
      const ov = st.override;
      if (pill) {
        pill.textContent = ov ? `⏱️ ${st.house_mode} (nadpisane)` : `🟢 ${st.house_mode} (Auto)`;
        pill.className = `pill ${ov ? "pill-warn" : "pill-ok"}`;
      }
      if (box) {
        const flags = [
          st.remote_audience ? '<span class="pill pill-warn">📞 REMOTE_AUDIENCE</span>' : "",
          st.private_mode ? '<span class="pill pill-warn">🔕 PRIVATE_MODE</span>' : "",
          st.children_present ? '<span class="pill pill-blue">👶 CHILDREN</span>' : "",
          `<span class="pill pill-muted">HA: ${esc(st.ha_house_mode || "day")}</span>`,
          `<span class="pill pill-muted">Obecni: ${esc((st.present_ids || []).join(", ") || "brak")}</span>`,
        ]
          .filter(Boolean)
          .join(" ");
        const ovHtml = ov
          ? `<div class="alert alert-warn mt-8">⏱️ Aktywne nadpisanie: <strong>${esc(ov.mode)}</strong> (${esc(ov.reason || "ręczne")}) — wygasa za <strong>${Math.max(1, Math.round((ov.remaining_s || 0) / 60))} min</strong> (${esc(fmtTime(ov.expires_at))}).</div>`
          : `<div class="muted-note mt-4">Brak aktywnego nadpisania — obowiązuje automatyczny stan z czujników/HPS.</div>`;
        box.innerHTML = `<div class="dbg-pills">${flags}</div>${ovHtml}`;
      }
    } catch (err) {
      if (box) box.innerHTML = `<div class="muted-note">Błąd HPS: ${esc(err.message)}</div>`;
    }
  };

  async function applyPresenceOverride(payload) {
    const res = await apiJson("/api/presence/override", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    showToast(res.active ? `Ustawiono tymczasowy tryb: ${res.override.mode} (${res.override.duration_minutes} min)` : "Przywrócono automatyczny tryb obecności (HPS)");
    await ext.loadPresenceStatus();
    pingHeaderStatus({ silent: true });
    if (activeTab === "proactive") loadProactiveTab(false).catch(() => {});
    if (activeTab === "home") ext.loadHomeTab();
  }

  // -------------------------------------------------------------------------
  // 4. Audio Zones & Satellites Map (Dell Wyse) + Test Announcement
  // -------------------------------------------------------------------------
  ext.loadAudioZones = async function loadAudioZones() {
    const grid = $("#audio-zones-grid");
    const gwPill = $("#audio-gw-status-pill");
    if (!grid) return;
    try {
      const data = await apiJson("/api/audio/zones");
      if (gwPill) {
        const gi = data.gateway_info || {};
        gwPill.textContent = data.gateway_ok
          ? `🟢 Gateway OK (${gi.stt_fast || "STT"} / ${gi.stt_accurate || "Pass2"})`
          : "🔴 Gateway niedostępny";
        gwPill.className = `pill ${data.gateway_ok ? "pill-ok" : "pill-err"}`;
      }
      grid.innerHTML = (data.zones || [])
        .map((z) => {
          const sats = (z.satellites || []).length;
          const lastL1 = z.last_utterance
            ? `Ost. głos: ${fmtTime(z.last_utterance.ts)} (${esc(z.last_utterance.speaker || "?")})`
            : "Brak nagrań L1";
          const l2Topic = z.active_l2?.topic ? `L2: ${esc(z.active_l2.topic.slice(0, 42))}` : "Brak aktywnego L2";
          return `<div class="zone-card ${z.private_mode ? "is-private" : ""}">
            <div class="card-header" style="margin-bottom:4px">
              <strong>📍 ${esc(z.zone)}</strong>
              <span class="pill ${z.private_mode ? "pill-warn" : "pill-ok"}">${z.private_mode ? "🔕 Prywatna" : "🎙️ Aktywna"}</span>
            </div>
            <div class="muted-note">RAM L1: <strong>${z.redis_l1_entries}</strong> • Satelity: <strong>${sats}</strong> • Obecni: ${esc((z.present_ids || []).join(", ") || "—")}</div>
            <div class="muted-note">${lastL1}</div>
            <div class="muted-note">${l2Topic}</div>
            <div class="btn-row mt-4">
              <button type="button" class="btn btn-secondary btn-xs" data-zone-test-tts="${esc(z.zone)}">🔊 Testuj głos</button>
              <button type="button" class="btn btn-secondary btn-xs" data-zone-toggle-priv="${esc(z.zone)}" data-zone-priv-next="${z.private_mode ? "0" : "1"}">${z.private_mode ? "🔓 Włącz" : "🔕 Wycisz"}</button>
            </div>
          </div>`;
        })
        .join("");
    } catch (err) {
      grid.innerHTML = `<div class="muted-note">Błąd stref audio: ${esc(err.message)}</div>`;
    }
  };

  // -------------------------------------------------------------------------
  // 5. One-Click Golden Prompts / Smoke Test Suite (0 Gemini quota)
  // -------------------------------------------------------------------------
  async function runSmokeTestsUI() {
    const btn = $("#btn-run-smoke-tests");
    const pill = $("#smoke-summary-pill");
    const grid = $("#smoke-results-grid");
    if (btn) btn.disabled = true;
    if (pill) { pill.textContent = "⏳ Wykonywanie 8 testów…"; pill.className = "pill pill-blue"; }
    try {
      const res = await apiJson("/api/system/smoke-test", { method: "POST", body: JSON.stringify({}) });
      if (pill) {
        pill.textContent = `${res.failed === 0 ? "✅" : "⚠️"} ${res.passed}/${res.total} OK (${res.elapsed_ms} ms • 0 Gemini)`;
        pill.className = `pill ${res.failed === 0 ? "pill-ok" : "pill-err"}`;
      }
      if (grid) {
        grid.innerHTML = (res.checks || [])
          .map((c) => {
            const icon = c.status === "ok" ? "✅" : (c.status === "warn" ? "⚠️" : "❌");
            return `<div class="smoke-item is-${esc(c.status)}">
              <div style="display:flex;justify-content:space-between;gap:6px">
                <strong>${icon} ${esc(c.title)}</strong>
                <span class="muted-note">${esc(c.latency_ms)} ms</span>
              </div>
              <div class="muted-note">${esc(c.detail)}</div>
            </div>`;
          })
          .join("");
      }
    } catch (err) {
      if (pill) { pill.textContent = "❌ Błąd"; pill.className = "pill pill-err"; }
      showToast(`Błąd testów regresji: ${err.message}`, true);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  // -------------------------------------------------------------------------
  // 6. Chat 1-Click Router Correction Strip
  // -------------------------------------------------------------------------
  ext.buildRouterFeedbackHtml = function buildRouterFeedbackHtml(question, currentRoute) {
    const q = String(question || "").trim();
    if (!q || !currentRoute || currentRoute === "WAKE_DENIED") return "";
    const opts = [
      ["LOCAL_HA", "💡 HA"],
      ["LOCAL_PRIVATE", "🏠 Bocian (lokalny)"],
      ["GEMINI_GENERAL", "☁️ Gemini (ogólne)"],
      ["GEMINI_WITH_CONTEXT", "☁️ Gemini + Kontekst"],
    ];
    const btns = opts
      .map(
        ([val, lbl]) =>
          `<button type="button" class="router-fb-btn ${val === currentRoute ? "is-current" : ""}" data-router-fb-q="${esc(q)}" data-router-fb-prev="${esc(currentRoute)}" data-router-fb-target="${esc(val)}" title="Zapisz jako przykład uczący dla routera E5">${lbl}</button>`
      )
      .join("");
    return `<div class="router-fb-bar"><span>🧭 Korekta routera (1 klik):</span>${btns}</div>`;
  };

  // -------------------------------------------------------------------------
  // 7. Knowledge Inbox, Filtered Bulk Approve/Reject, Manual L3 & Embeddings
  // -------------------------------------------------------------------------
  const inboxSelectedFactIds = new Set();
  let inboxTotalMatching = 0;
  let inboxVisibleFactIds = [];
  let inboxSearchTimer = null;
  let inboxPendingBulk = null; // { action, payload, dryRes }

  function getInboxFilterPayload() {
    const df = ($("#inbox-f-date-from")?.value || "").trim();
    const dt = ($("#inbox-f-date-to")?.value || "").trim();
    const sc = ($("#inbox-f-scope")?.value || "").trim();
    const cat = ($("#inbox-f-category")?.value || "").trim();
    const ds = ($("#inbox-f-date-src")?.value || "").trim();
    const confRaw = ($("#inbox-f-conf")?.value || "").trim();
    const q = ($("#inbox-f-q")?.value || "").trim();
    const out = {};
    if (df) out.fact_date_from = df;
    if (dt) out.fact_date_to = dt;
    if (sc) out.scope = sc;
    if (cat) out.category = cat;
    if (ds) out.date_source = ds;
    if (confRaw.startsWith("ge:")) out.min_confidence = Number(confRaw.slice(3));
    if (confRaw.startsWith("le:")) out.max_confidence = Number(confRaw.slice(3));
    if (q) out.q = q;
    return out;
  }

  function updateInboxBulkControls() {
    const selCnt = inboxSelectedFactIds.size;
    const sumEl = $("#inbox-bulk-summary");
    const cBtn = $("#btn-inbox-bulk-confirm");
    const dBtn = $("#btn-inbox-bulk-delete");
    const selAll = $("#inbox-select-all");
    const resetBtn = $("#btn-inbox-filter-reset");
    const hasFilter = Object.keys(getInboxFilterPayload()).length > 0;
    if (resetBtn) resetBtn.classList.toggle("hidden", !hasFilter);

    const effCount = selCnt > 0 ? selCnt : inboxTotalMatching;
    const modeLbl = selCnt > 0 ? "zaznaczone" : "pasujące";
    if (sumEl) {
      sumEl.innerHTML = selCnt > 0
        ? `Zaznaczono: <strong>${selCnt}</strong> (dopasowano w bazie: ${inboxTotalMatching})`
        : `Dopasowano w bazie: <strong>${inboxTotalMatching}</strong> (wyświetlono: ${inboxVisibleFactIds.length})`;
    }
    if (cBtn) {
      cBtn.disabled = effCount <= 0;
      cBtn.textContent = `✅ Zatwierdź ${modeLbl} (${effCount})`;
    }
    if (dBtn) {
      dBtn.disabled = effCount <= 0;
      dBtn.textContent = `🗑️ Odrzuć ${modeLbl} (${effCount})`;
    }
    if (selAll) {
      selAll.checked = inboxVisibleFactIds.length > 0 && inboxVisibleFactIds.every((id) => inboxSelectedFactIds.has(id));
      selAll.indeterminate = selCnt > 0 && !selAll.checked;
    }
  }

  function hideInboxBulkPreview() {
    inboxPendingBulk = null;
    const box = $("#inbox-bulk-preview");
    if (box) { box.classList.add("hidden"); box.innerHTML = ""; }
  }

  async function previewInboxBulkAction(action) {
    const selIds = Array.from(inboxSelectedFactIds);
    const flt = getInboxFilterPayload();
    const payload = selIds.length > 0
      ? { action, dry_run: true, fact_ids: selIds }
      : { action, dry_run: true, filters: { confirmed: "unconfirmed", ...flt } };
    const box = $("#inbox-bulk-preview");
    if (box) {
      box.classList.remove("hidden");
      box.className = "alert alert-info mt-8";
      box.textContent = "⏳ Przygotowuję podgląd masowej operacji…";
    }
    try {
      const res = await apiJson("/api/memory/inbox/bulk-facts", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      const n = Number(res.matched_count || 0);
      if (n <= 0) {
        if (box) {
          box.className = "alert alert-warn mt-8";
          box.textContent = "Brak faktów L3 spełniających wybrane kryteria.";
        }
        inboxPendingBulk = null;
        return;
      }
      inboxPendingBulk = { action, payload: { ...payload, dry_run: false }, dryRes: res };
      const isDel = action === "delete";
      const verb = isDel ? "ODRZUCIĆ (trwale usunąć)" : "ZATWIERDZIĆ";
      const scopesStr = Object.entries(res.scope_breakdown || {}).map(([k, v]) => `${k}: ${v}`).join(" • ");
      const dateSpan = res.date_min && res.date_max
        ? (res.date_min === res.date_max ? fmtDateOnly(res.date_min) : `${fmtDateOnly(res.date_min)} → ${fmtDateOnly(res.date_max)}`)
        : "—";
      const samplesHtml = (res.sample_facts || [])
        .map((f) => `<div class="muted-note" style="font-size:12px">• <strong>#${f.fact_id}</strong> [${esc(fmtDateOnly(f.fact_date))} • ${esc(f.category)} • conf ${f.confidence}] ${esc(f.content)}</div>`)
        .join("");
      if (box) {
        box.className = `alert ${isDel ? "alert-err" : "alert-warn"} mt-8`;
        box.innerHTML = `
          <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px">
            <div>
              <strong>Podgląd operacji masowej:</strong> czy na pewno chcesz <strong>${verb}</strong> <strong>${n}</strong> fakt(ów) L3?
              <div class="muted-note mt-4">Zakres dat efektywnych: <code>${esc(dateSpan)}</code>${scopesStr ? ` • Zakresy: <code>${esc(scopesStr)}</code>` : ""}${selIds.length > 0 ? " • tryb: wybrane checkboxy" : " • tryb: wszystkie pasujące do filtrów w bazie"}</div>
            </div>
            <div class="btn-row">
              <button type="button" id="btn-inbox-bulk-exec" class="btn ${isDel ? "btn-danger" : "btn-primary"} btn-sm">${isDel ? `🗑️ Tak, odrzuć (${n})` : `✅ Tak, zatwierdź (${n})`}</button>
              <button type="button" id="btn-inbox-bulk-cancel" class="btn btn-secondary btn-sm">Anuluj</button>
            </div>
          </div>
          ${samplesHtml ? `<div class="mt-8" style="border-top:1px solid rgba(255,255,255,0.08);padding-top:6px"><div class="muted-note" style="font-size:11.5px;margin-bottom:3px">Przykładowe dopasowane fakty (pierwsze ${Math.min(n, (res.sample_facts || []).length)} z ${n}):</div>${samplesHtml}</div>` : ""}
        `;
      }
    } catch (err) {
      hideInboxBulkPreview();
      showToast(err.message, true);
    }
  }

  async function executeInboxBulkAction() {
    if (!inboxPendingBulk) return;
    const { action, payload } = inboxPendingBulk;
    const btn = $("#btn-inbox-bulk-exec");
    if (btn) { btn.disabled = true; btn.textContent = "⏳ Wykonywanie…"; }
    try {
      const res = await apiJson("/api/memory/inbox/bulk-facts", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      hideInboxBulkPreview();
      inboxSelectedFactIds.clear();
      const verb = action === "delete" ? "Odrzucono" : "Zatwierdzono";
      showToast(`${action === "delete" ? "🗑️" : "✅"} ${verb} ${res.affected_count ?? 0} faktów L3`);
      await ext.loadKnowledgeInbox();
      if (activeTab === "memory") loadMemory().catch(() => {});
    } catch (err) {
      showToast(err.message, true);
      if (btn) btn.disabled = false;
    }
  }

  ext.loadKnowledgeInbox = async function loadKnowledgeInbox() {
    const pills = $("#kb-inbox-pills");
    const uList = $("#inbox-unconf-list");
    const cList = $("#inbox-conflicts-list");
    const dList = $("#inbox-dups-list");
    if (!uList) return;
    hideInboxBulkPreview();
    try {
      const flt = getInboxFilterPayload();
      const qs = new URLSearchParams({ limit: "60" });
      for (const [k, v] of Object.entries(flt)) {
        if (v !== undefined && v !== null && String(v) !== "") qs.set(k, String(v));
      }
      const data = await apiJson(`/api/memory/inbox?${qs.toString()}`);
      const emb = data.embeddings || {};
      const unconf = data.unconfirmed_l3 || [];
      const confs = data.potential_conflicts || [];
      const dups = data.duplicate_entities || [];
      const ignoredDups = data.ignored_duplicate_entities || [];
      const totalAll = Number(data.unconfirmed_total_all ?? unconf.length);
      inboxTotalMatching = Number(data.unconfirmed_total_matching ?? unconf.length);
      inboxVisibleFactIds = unconf.map((f) => Number(f.fact_id));
      // Prune selections no longer visible in current filter
      const visSet = new Set(inboxVisibleFactIds);
      for (const id of Array.from(inboxSelectedFactIds)) {
        if (!visSet.has(id)) inboxSelectedFactIds.delete(id);
      }

      // Populate dynamic category filter while preserving single or multi-select value
      const catSel = $("#inbox-f-category");
      if (catSel && Array.isArray(data.available_categories)) {
        const prevCat = catSel.value || "";
        const prevTokens = window.AlfredListKit?.splitMultiFilter ? window.AlfredListKit.splitMultiFilter(prevCat) : (prevCat ? [prevCat] : []);
        const cats = Array.from(new Set([...data.available_categories, ...prevTokens])).sort();
        catSel.innerHTML = ['<option value="">Wszystkie kategorie</option>']
          .concat(cats.map((c) => `<option value="${esc(c)}">${esc(c)}</option>`))
          .join("");
        if (window.AlfredListKit?.restoreSelectValue) window.AlfredListKit.restoreSelectValue(catSel, prevCat, "");
        else catSel.value = prevCat;
      }

      if ($("#inbox-unconf-cnt")) {
        $("#inbox-unconf-cnt").textContent = inboxTotalMatching === totalAll
          ? String(totalAll)
          : `${inboxTotalMatching} / ${totalAll}`;
      }
      if ($("#inbox-conflicts-cnt")) $("#inbox-conflicts-cnt").textContent = String(confs.length);
      if ($("#inbox-dups-cnt")) $("#inbox-dups-cnt").textContent = String(dups.length);
      const inbBadge = $("#memory-inbox-tab-badge");
      if (inbBadge) {
        const tot = totalAll + confs.length + dups.length;
        inbBadge.textContent = String(tot);
        inbBadge.className = `pill ${tot > 0 ? "pill-warn" : "pill-muted"}`;
      }
      ext.renderSidebarBadges({ memory: totalAll });

      const missTotal = (emb.l2_missing || 0) + (emb.l3_missing || 0);
      if (pills) {
        pills.innerHTML = [
          `<span class="pill ${totalAll ? "pill-warn" : "pill-ok"}">Niepotwierdzone L3: ${totalAll}</span>`,
          `<span class="pill ${confs.length ? "pill-warn" : "pill-ok"}">Potencjalne konflikty L3: ${confs.length}</span>`,
          `<span class="pill ${dups.length ? "pill-purple" : "pill-ok"}">Duplikaty encji KG: ${dups.length}</span>`,
          `<span class="pill ${missTotal > 0 ? "pill-warn" : "pill-ok"}">Brakujące wektory pgvector: L2=${emb.l2_missing ?? 0} / L3=${emb.l3_missing ?? 0}</span>`,
        ].join("");
      }

      uList.innerHTML = unconf.length
        ? unconf
            .map((f) => {
              const dtStr = fmtDateOnly(f.fact_date || f.created_at);
              const dtTip = [
                `Data faktu (${factDateSourceMeta(f.fact_date_source).label})`,
                f.source_occurred_at ? `rozmowa: ${fmtTime(f.source_occurred_at)}` : "",
                f.created_at ? `dodano: ${fmtDateOnly(f.created_at)}` : "",
              ].filter(Boolean).join(" • ");
              const chk = inboxSelectedFactIds.has(Number(f.fact_id)) ? "checked" : "";
              return `<div class="inbox-item">
                <div class="dbg-pills">
                  <label class="chk" style="margin:0;gap:4px"><input type="checkbox" class="inbox-fact-chk" data-inbox-chk-id="${f.fact_id}" ${chk} /> <span class="muted-note">#${f.fact_id}</span></label>
                  ${scopePillHtml(f.scope, f.flags)}
                  <span class="pill pill-blue">${esc(f.category)}</span>
                  <span class="pill pill-muted" title="${esc(dtTip)}">📅 ${esc(dtStr)}</span>
                  ${factDateBadgeHtml(f.fact_date_source)}
                  <span class="muted-note">conf ${f.confidence}</span>
                </div>
                <div>${esc(f.content)}</div>
                <div class="btn-row">
                  <button type="button" class="btn btn-primary btn-xs" data-inbox-fact-act="confirm" data-inbox-fact-id="${f.fact_id}">✅ Zatwierdź</button>
                  <button type="button" class="btn btn-danger btn-xs" data-inbox-fact-act="delete" data-inbox-fact-id="${f.fact_id}">🗑️ Odrzuć</button>
                </div>
              </div>`;
            })
            .join("")
        : `<div class="muted-note">${Object.keys(flt).length ? "Brak niepotwierdzonych faktów L3 spełniających wybrane filtry." : "✅ Brak niepotwierdzonych faktów L3."}</div>`;

      updateInboxBulkControls();

      cList.innerHTML = confs.length
        ? confs
            .map(
              (c) => `<div class="inbox-item is-conflict">
                <div class="dbg-pills"><span class="pill pill-warn">${esc(c.reason)}</span> <span class="pill pill-muted">${esc(c.category)}</span></div>
                <div class="muted-note"><strong>A (#${c.fact_a.fact_id} • ${esc(fmtDateOnly(c.fact_a.fact_date || c.fact_a.created_at))}):</strong> ${esc(c.fact_a.content)}</div>
                <div class="muted-note"><strong>B (#${c.fact_b.fact_id} • ${esc(fmtDateOnly(c.fact_b.fact_date || c.fact_b.created_at))}):</strong> ${esc(c.fact_b.content)}</div>
                <div class="btn-row">
                  <button type="button" class="btn btn-danger btn-xs" data-inbox-fact-act="delete" data-inbox-fact-id="${c.fact_a.fact_id}">🗑️ Usuń A</button>
                  <button type="button" class="btn btn-danger btn-xs" data-inbox-fact-act="delete" data-inbox-fact-id="${c.fact_b.fact_id}">🗑️ Usuń B</button>
                </div>
              </div>`
            )
            .join("")
        : '<div class="muted-note">✅ Brak wykrytych sprzeczności w faktach L3.</div>';

      const activeDupsHtml = dups.length
        ? dups
            .map(
              (d) => `<div class="inbox-item">
                <div class="dbg-pills"><span class="pill pill-purple">${esc(d.kind)}</span> <span class="muted-note">${esc(d.reason)}</span></div>
                <div><strong>${esc(d.entity_a.name)}</strong> ↔ <strong>${esc(d.entity_b.name)}</strong></div>
                <div class="btn-row">
                  <button type="button" class="btn btn-primary btn-xs" data-inbox-merge-src="${d.entity_b.entity_id}" data-inbox-merge-dst="${d.entity_a.entity_id}">🔀 Scal w „${esc(d.entity_a.name)}”</button>
                  <button type="button" class="btn btn-secondary btn-xs" data-inbox-merge-src="${d.entity_a.entity_id}" data-inbox-merge-dst="${d.entity_b.entity_id}">🔀 Scal w „${esc(d.entity_b.name)}”</button>
                  <button type="button" class="btn btn-ghost btn-xs" data-inbox-ignore-a="${d.entity_a.entity_id}" data-inbox-ignore-b="${d.entity_b.entity_id}" data-inbox-ignore-reason="${esc(d.reason || "")}" title="Oznacz te encje jako różne — nie sugeruj więcej ich scalania">🙈 Ignoruj</button>
                </div>
              </div>`
            )
            .join("")
        : '<div class="muted-note">✅ Brak potencjalnych duplikatów encji KG.</div>';

      const ignoredDupsHtml = ignoredDups.length
        ? `<details class="mt-8">
            <summary class="muted-note" style="cursor:pointer;font-size:12px">🙈 Ignorowane pary (${ignoredDups.length})</summary>
            <div class="kv-list mt-4">
              ${ignoredDups
                .map(
                  (ig) => `<div class="inbox-item" style="opacity:0.85">
                    <div class="dbg-pills"><span class="pill pill-muted">${esc(ig.kind || "kg")}</span> ${ig.reason ? `<span class="muted-note">${esc(ig.reason)}</span>` : ""}</div>
                    <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
                      <span><strong>${esc(ig.name_a)}</strong> ↔ <strong>${esc(ig.name_b)}</strong></span>
                      <button type="button" class="btn btn-ghost btn-xs" data-inbox-unignore-a="${ig.entity_a_id}" data-inbox-unignore-b="${ig.entity_b_id}" title="Przywróć parę do sprawdzania duplikatów">↩️ Przywróć</button>
                    </div>
                  </div>`
                )
                .join("")}
            </div>
          </details>`
        : "";

      dList.innerHTML = activeDupsHtml + ignoredDupsHtml;
    } catch (err) {
      uList.innerHTML = `<div class="muted-note">Błąd skrzynki: ${esc(err.message)}</div>`;
    }
  };

  ext.openManualL3Modal = function openManualL3Modal() {
    $("#manual-l3-modal")?.classList.remove("hidden");
    $("#ml3-content")?.focus();
  };

  // -------------------------------------------------------------------------
  // 8. Semantic RAG Search Playground (0 LLM calls)
  // -------------------------------------------------------------------------
  async function runRagPlayground() {
    const q = ($("#rag-test-q")?.value || "").trim();
    const out = $("#rag-test-output");
    if (!q) return showToast("Wpisz pytanie testowe dla RAG", true);
    if (out) out.innerHTML = '<div class="muted-note">⏳ Przeszukuję KG + pgvector L3/L2 + Router E5 (bez LLM)…</div>';
    try {
      const res = await apiJson("/api/memory/rag-test", {
        method: "POST",
        body: JSON.stringify({
          question: q,
          speaker: $("#rag-test-speaker")?.value || window.AlfredAuth?.getCurrentUserId?.() || window.AlfredHousehold?.primaryAdultId?.() || "przemek",
          house_mode: $("#rag-test-mode")?.value || window.AlfredHousehold?.primarySoloMode?.() || "SOLO_PRZEMEK",
          channel: $("#rag-test-channel")?.value || "public",
        }),
      });
      const rt = res.router || {};
      const probs = Object.entries(rt.probabilities || {})
        .sort((a, b) => Number(b[1]) - Number(a[1]))
        .map(([k, v]) => `<span class="pill pill-muted">${esc(k)}: <strong>${Math.round(Number(v) * 100)}%</strong></span>`)
        .join(" ");
      const l3Vec = (res.l3_vector_top || [])
        .map((x) => `<div class="dbg-item">${scopePillHtml(x.scope)} <span class="pill pill-blue">cos ${x.cosine_sim}</span> <span class="pill pill-muted">📅 ${esc(fmtDateOnly(x.fact_date || x.created_at))}</span> ${esc(x.content)}</div>`)
        .join("") || '<div class="muted-note">Brak wektorów L3</div>';
      const l2Vec = (res.l2_vector_top || [])
        .map((x) => `<div class="dbg-item">${scopePillHtml(x.scope)} <span class="pill pill-purple">cos ${x.cosine_sim}</span> <span class="pill pill-muted">📅 ${esc(fmtDateOnly(x.updated_at || x.created_at))}</span> <strong>${esc(x.topic || x.session_id)}</strong><div class="muted-note">${esc(x.summary_preview)}</div></div>`)
        .join("") || '<div class="muted-note">Brak wektorów L2</div>';
      const withheldHtml = (res.l3_withheld || []).length
        ? `<div class="alert alert-warn mt-8">🔐 Wstrzymane przez politykę prywatności (${res.l3_withheld.length}): ${res.l3_withheld.map((f) => esc(f.content)).join(" • ")}</div>`
        : "";
      out.innerHTML = `
        <div class="dbg-pills">
          <span class="pill pill-ok">⚡ ${res.elapsed_ms} ms • 0 LLM</span>
          <span class="pill pill-blue">Tier: ${esc(res.max_tier_reached || "—")}</span>
          <span class="pill pill-purple">Router: ${esc(rt.target || "—")} (${Math.round(Number(rt.confidence || 0) * 100)}%)</span>
          <span class="pill ${res.past_l2_gate?.triggered ? "pill-warn" : "pill-muted"}">Bramka arch. L2: ${res.past_l2_gate?.triggered ? "TAK" : "NIE"} (${res.past_l2_gate?.score ?? 0})</span>
          <span class="pill pill-muted">Zakresy: ${esc((res.allowed_scopes || []).join(", "))}</span>
          ${res.pii?.changed ? `<span class="pill pill-warn">🕶️ PII: ${esc((res.pii.masked_tags || []).join(", "))}</span>` : ""}
        </div>
        <div class="dbg-pills mt-4">${probs}</div>
        ${withheldHtml}
        <div class="grid-2 mt-8">
          <div class="subcard"><strong>🧠 Top pgvector L3 (cosine similarity)</strong><div class="dbg-item-list mt-4">${l3Vec}</div></div>
          <div class="subcard"><strong>🧵 Top pgvector L2 (cosine similarity)</strong><div class="dbg-item-list mt-4">${l2Vec}</div></div>
        </div>`;
    } catch (err) {
      if (out) out.innerHTML = `<div class="alert alert-err">Błąd RAG Playground: ${esc(err.message)}</div>`;
    }
  }

  // -------------------------------------------------------------------------
  // 9. Chronological Person / Topic Timeline Modal
  // -------------------------------------------------------------------------
  function renderTimelineItems() {
    const list = $("#timeline-list");
    const filt = $("#timeline-filters");
    if (!list || !timelineCache) return;
    const counts = timelineCache.counts || {};
    const allEvs = timelineCache.events || [];
    const kinds = [
      ["all", `🌐 Wszystkie (${allEvs.length})`],
      ["l3", `🧠 L3 (${counts.l3 || 0})`],
      ["l2", `🧵 L2 (${counts.l2 || 0})`],
      ["l1", `🎙️ L1 (${counts.l1 || 0})`],
      ["message", `💬 Czaty (${counts.message || 0})`],
      ["reminder", `📅 Terminy (${counts.reminder || 0})`],
      ["kg", `🕸️ KG (${counts.kg || 0})`],
    ];
    if (filt) {
      filt.innerHTML = kinds
        .map(
          ([k, lbl]) =>
            `<button type="button" class="chip ${timelineActiveKind === k ? "btn-primary" : ""}" data-tl-filter="${k}">${lbl}</button>`
        )
        .join("");
    }
    const visible = timelineActiveKind === "all" ? allEvs : allEvs.filter((e) => e.kind === timelineActiveKind);
    list.innerHTML = visible.length
      ? visible
          .map((e) => {
            const threadBtn =
              e.kind === "message" && e.meta?.platform && e.meta?.chat_id
                ? `<button type="button" class="btn btn-secondary btn-xs" data-open-chat-thread="${esc(e.meta.platform)}" data-chat-id="${esc(e.meta.chat_id)}" data-chat-name="${esc(e.meta.chat_name || "")}">💬 Otwórz wątek</button>`
                : "";
            const tsLabel = e.kind === "l3"
              ? `${esc(fmtDateOnly(e.meta?.fact_date || e.ts))} ${factDateBadgeHtml(e.meta?.fact_date_source)}`
              : esc(fmtTime(e.ts));
            const auditNote =
              e.meta?.created_at && isoDayKey(e.meta.created_at) !== isoDayKey(e.meta?.fact_date || e.ts)
                ? ` <span class="muted-note" title="Data zapisu / wczytania do bazy">(${e.kind === "message" ? "wczytano" : "dodano"}: ${esc(fmtDateOnly(e.meta.created_at))})</span>`
                : "";
            return `<div class="timeline-node" data-kind="${esc(e.kind)}">
              <div style="display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;align-items:center">
                <span><strong>${esc(e.title)}</strong> ${scopePillHtml(e.scope)}</span>
                <span class="muted-note">${tsLabel}${auditNote} ${threadBtn}</span>
              </div>
              <div class="mt-4">${esc(e.text || "")}</div>
            </div>`;
          })
          .join("")
      : '<div class="muted-note">Brak wpisów na osi czasu dla wybranego filtra.</div>';
  }

  ext.openTimeline = async function openTimeline({ personId = "", query = "" } = {}) {
    const modal = $("#timeline-modal");
    const list = $("#timeline-list");
    if (!modal || !list) return;
    timelineActiveKind = "all";
    $("#timeline-title").textContent = `🕒 Oś czasu: ${query || personId}`;
    $("#timeline-subtitle").textContent = "Ładowanie chronologicznej historii z L1, L2, L3, czatów, przypomnień i KG…";
    list.innerHTML = '<div class="muted-note">⏳ Ładowanie…</div>';
    modal.classList.remove("hidden");
    try {
      const qs = new URLSearchParams();
      if (personId) qs.set("person_id", personId);
      if (query) qs.set("q", query);
      qs.set("limit", "100");
      timelineCache = await apiJson(`/api/timeline?${qs.toString()}`);
      $("#timeline-title").textContent = `🕒 Oś czasu: ${timelineCache.query || personId}`;
      $("#timeline-subtitle").textContent = `Frazy: ${(timelineCache.terms || []).join(", ")} • ${timelineCache.events.length} zdarzeń (${timelineCache.debug_mode ? "HOUSEHOLD + Sejfy" : "HOUSEHOLD"})`;
      renderTimelineItems();
    } catch (err) {
      list.innerHTML = `<div class="alert alert-err">Błąd osi czasu: ${esc(err.message)}</div>`;
    }
  };

  // -------------------------------------------------------------------------
  // 10. Messenger-Style Chat Thread View (+ Ignore in L2/L3)
  // -------------------------------------------------------------------------
  ext.openChatThread = async function openChatThread({ platform, chatId = "", chatName = "" }) {
    const modal = $("#chat-thread-modal");
    const stage = $("#thread-stage");
    if (!modal || !stage) return;
    currentThreadCtx = { platform, chatId, chatName };
    $("#thread-title").textContent = `💬 ${chatName || chatId} (${platform})`;
    $("#thread-subtitle").textContent = "Ładowanie wiadomości wątku…";
    stage.innerHTML = '<div class="muted-note">⏳ Ładowanie…</div>';
    modal.classList.remove("hidden");
    try {
      const qs = new URLSearchParams({ platform: platform || "", limit: "120" });
      if (chatId) qs.set("chat_id", chatId);
      if (chatName) qs.set("chat_name", chatName);
      const data = await apiJson(`/api/memory/chat-thread?${qs.toString()}`);
      $("#thread-title").textContent = `💬 ${data.chat_name || chatId} (${data.platform})`;
      $("#thread-subtitle").textContent = `${data.count} wiadomości • ${data.is_group ? "Czat grupowy" : "Rozmowa 1:1"} • Możesz wykluczyć pojedyncze wiadomości (np. spam/memy) z kompresji L2/L3.`;
      const scPill = $("#thread-scope-pill");
      if (scPill) scPill.innerHTML = scopePillHtml(data.scope);
      const msgs = data.messages || [];
      stage.innerHTML = msgs.length
        ? msgs
            .map((m) => {
              const isRes = window.AlfredHousehold
                ? window.AlfredHousehold.isAdult(m.sender_person_id)
                : ["przemek", "marta"].includes(String(m.sender_person_id || "").toLowerCase());
              const kindTag = m.kind === "voice" ? '<span class="pill pill-warn">🎙️ Głosówka F25</span>' : (m.kind === "image" ? '<span class="pill pill-blue">🖼️ Zdjęcie</span>' : (m.kind === "video" ? '<span class="pill pill-purple">🎬 Wideo</span>' : (m.kind === "file" ? '<span class="pill pill-muted">📎 Plik</span>' : "")));
              const thumb = m.has_media
                ? `<img class="chat-msg-thumb mt-4" src="/api/media/message/${m.msg_id}?thumb=1&w=260&h=220" data-lightbox-msg="${m.msg_id}" alt="Zdjęcie" loading="lazy" />`
                : "";
              const l2Pill = m.ignored_for_l2
                ? '<span class="pill pill-muted">🚫 Pominięta w L2</span>'
                : (m.compressed_to_l2 ? '<span class="pill pill-ok">🧵 W L2</span>' : '<span class="pill pill-blue">⏳ Czeka na L2</span>');
              const ignBtn = m.ignored_for_l2
                ? `<button type="button" class="btn btn-secondary btn-xs" data-thread-ignore-id="${m.msg_id}" data-thread-ignore-val="0">♻️ Przywróć do L2</button>`
                : `<button type="button" class="btn btn-secondary btn-xs" data-thread-ignore-id="${m.msg_id}" data-thread-ignore-val="1">🚫 Ignoruj w L2</button>`;
              return `<div class="thread-msg ${isRes ? "is-resident" : ""} ${m.ignored_for_l2 ? "is-ignored" : ""}">
                <div class="thread-msg-head">
                  <strong>${esc(m.sender_name || m.sender_person_id || "?")}</strong>
                  <span>${esc(fmtTime(m.sent_at))}</span>
                </div>
                ${kindTag ? `<div>${kindTag}</div>` : ""}
                ${thumb}
                <div style="white-space:pre-wrap;word-break:break-word">${esc(m.content || "")}</div>
                <div class="btn-row mt-4" style="justify-content:space-between">${l2Pill}${ignBtn}</div>
              </div>`;
            })
            .join("")
        : '<div class="muted-note">Brak wiadomości w tym wątku.</div>';
      stage.scrollTop = stage.scrollHeight;
    } catch (err) {
      stage.innerHTML = `<div class="alert alert-err">Błąd ładowania wątku: ${esc(err.message)}</div>`;
    }
  };

  // -------------------------------------------------------------------------
  // 11. Biometrics Similarity Matrix & Sample Outlier Cohesion
  // -------------------------------------------------------------------------
  ext.loadBiometricsMatrix = async function loadBiometricsMatrix() {
    const tblWrap = $("#bio-matrix-table-wrap");
    const risksBox = $("#bio-matrix-risks");
    const outList = $("#bio-outliers-list");
    const outCnt = $("#bio-outliers-cnt");
    if (!tblWrap) return;
    tblWrap.innerHTML = '<div class="muted-note">⏳ Obliczanie macierzy podobieństwa cosinusowego i spójności próbek WAV…</div>';
    try {
      const data = await apiJson("/api/audio/biometrics/matrix");
      const persons = data.persons || [];
      if (!data.available || !persons.length) {
        tblWrap.innerHTML = '<div class="muted-note">Zarejestruj wzorce głosu przynajmniej 1 osoby, aby wyświetlić macierz podobieństwa i spójność próbek.</div>';
        if (risksBox) risksBox.innerHTML = "";
        if (outList) outList.innerHTML = "";
        return;
      }

      const risks = data.risky_pairs || [];
      if (risksBox) {
        risksBox.innerHTML = risks.length
          ? `<div class="alert alert-warn">⚠️ Wykryto zbliżone głosy względem progu (${Math.round(data.threshold * 100)}%): ${risks.map((r) => `<strong>${esc(r.name_a)} ↔ ${esc(r.name_b)} (${Math.round(r.similarity * 100)}%)</strong>`).join(" • ")}. Rozważ podniesienie progu lub dogranie wyraźniejszych próbek.</div>`
          : `<div class="alert alert-ok">✅ Dobra separacja wszystkich ${persons.length} profili względem progu ${Math.round(data.threshold * 100)}% (min. przewaga ${Math.round(data.min_margin * 100)}%).</div>`;
      }

      const headCols = persons.map((p) => `<th>${esc(p.display_name)}</th>`).join("");
      const bodyRows = (data.matrix || [])
        .map((row) => {
          const cells = persons
            .map((col) => {
              const v = Number(row.scores?.[col.person_id] ?? 0);
              const pct = Math.round(v * 100);
              let cls = "is-safe";
              if (row.person_id === col.person_id) cls = "is-self";
              else if (v >= data.threshold) cls = "is-risk";
              else if (v >= data.threshold - 0.08) cls = "is-warn";
              return `<td class="bio-matrix-cell ${cls}">${pct}%</td>`;
            })
            .join("");
          return `<tr><th>${esc(row.display_name)}</th>${cells}</tr>`;
        })
        .join("");
      tblWrap.innerHTML = `<table class="data-table"><thead><tr><th>Profil</th>${headCols}</tr></thead><tbody>${bodyRows}</tbody></table>`;

      const outs = data.outliers || [];
      if (outCnt) {
        outCnt.textContent = `${outs.length} / ${(data.samples || []).length} próbek`;
        outCnt.className = `pill ${outs.length > 0 ? "pill-warn" : "pill-ok"}`;
      }
      if (outList) {
        outList.innerHTML = outs.length
          ? outs
              .map((sp) => {
                const playUrl = `/api/audio/biometrics/sample?person_id=${encodeURIComponent(sp.person_id)}&sample_id=${encodeURIComponent(sp.sample_id)}`;
                return `<div class="inbox-item is-conflict">
                  <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
                    <span><strong>${esc(sp.display_name)}</strong> • <code>${esc(sp.sample_id)}</code> • <span class="pill pill-warn">spójność ${Math.round(sp.cohesion * 100)}%</span> • ${(sp.duration_ms / 1000).toFixed(1)} s ${sp.label ? `• „${esc(sp.label)}”` : ""}</span>
                    <div class="btn-row">
                      <button type="button" class="btn btn-secondary btn-xs" data-vp-play-url="${esc(playUrl)}">▶️ Odsłuchaj</button>
                      <button type="button" class="btn btn-danger btn-xs" data-bio-del-sample-pid="${esc(sp.person_id)}" data-bio-del-sample-sid="${esc(sp.sample_id)}">🗑️ Usuń słabą próbkę</button>
                    </div>
                  </div>
                </div>`;
              })
              .join("")
          : '<div class="muted-note">✅ Wszystkie zapisane próbki WAV mają dobrą spójność (≥ 65%) z wzorcem swojej osoby.</div>';
      }
    } catch (err) {
      tblWrap.innerHTML = `<div class="alert alert-err">Błąd macierzy biometrii: ${esc(err.message)}</div>`;
    }
  };

  // -------------------------------------------------------------------------
  // 12. Smart Bulk Contact & Osoba# Match Suggestions (Persons Tab)
  // -------------------------------------------------------------------------
  ext.loadPersonMatchSuggestions = async function loadPersonMatchSuggestions() {
    const list = $("#match-sug-list");
    const pill = $("#match-sug-pill");
    const highBtn = $("#btn-match-sug-accept-high");
    if (!list) return;
    try {
      const data = await apiJson("/api/persons/match-suggestions?limit=30");
      matchSuggestionsCache = data.suggestions || [];
      const highCnt = matchSuggestionsCache.filter((s) => s.confidence >= 0.85).length;
      ext.renderSidebarBadges({ persons: highCnt });
      if (pill) {
        pill.textContent = `${matchSuggestionsCache.length} sugestii • ${data.unknown_clusters_count || 0} Osoba#`;
        pill.className = `pill ${matchSuggestionsCache.length > 0 ? "pill-blue" : "pill-muted"}`;
      }
      if (highBtn) {
        highBtn.disabled = highCnt === 0;
        highBtn.textContent = highCnt > 0 ? `✅ Zatwierdź pewne (${highCnt} ≥ 85%)` : "✅ Zatwierdź pewne (≥ 85%)";
      }
      const contactRows = matchSuggestionsCache.map(
        (s, i) => `<div class="inbox-item">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
            <span>
              <span class="pill pill-purple">${esc(s.platform)}</span>
              <strong>${esc(s.contact_name || s.sender_id)}</strong>
              ${s.phone ? `<code>${esc(s.phone)}</code>` : ""}
              → <strong>${esc(s.suggested_display_name)}</strong>
              <span class="pill ${s.confidence >= 0.85 ? "pill-ok" : "pill-warn"}">${Math.round(s.confidence * 100)}% (${esc(s.reason)})</span>
            </span>
            <button type="button" class="btn btn-primary btn-xs" data-accept-match-idx="${i}">🔗 Przypisz</button>
          </div>
        </div>`
      );
      const clRows = (data.unknown_clusters || []).map(
        (cl) => `<div class="inbox-item">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
            <span><span class="pill pill-warn">🔍 ${esc(cl.display_name || cl.cluster_id)}</span> ${cl.utterance_count} wyp. (${cl.samples_count} WAV) ${cl.last_text ? `• „${esc(cl.last_text.slice(0, 60))}”` : ""}</span>
            <button type="button" class="btn btn-secondary btn-xs" data-goto-bio-cluster="${esc(cl.cluster_id)}">🧬 Przypisz w Biometrii →</button>
          </div>
        </div>`
      );
      list.innerHTML = [...contactRows, ...clRows].join("") || '<div class="muted-note">✅ Brak oczywistych niezmapowanych kontaktów ani nieznanych mówców Osoba#.</div>';
    } catch (err) {
      list.innerHTML = `<div class="muted-note">Błąd sugestii: ${esc(err.message)}</div>`;
    }
  };

  // -------------------------------------------------------------------------
  // 13. Proactive: Known Places & iCal Feeds Editor + Morning Briefing
  // -------------------------------------------------------------------------
  function addPlaceRow(name = "", minutes = 15) {
    const wrap = $("#places-rows-wrap");
    if (!wrap) return;
    const row = document.createElement("div");
    row.className = "kv-edit-row";
    row.innerHTML = `
      <input type="text" class="place-name-in" value="${esc(name)}" placeholder="Nazwa miejsca (np. przedszkole, dentysta)" />
      <input type="number" class="place-min-in" min="0" max="360" value="${Number(minutes) || 0}" title="Czas dojazdu w minutach" />
      <span class="muted-note">min</span>
      <button type="button" class="btn btn-danger btn-xs" data-rm-edit-row="1" title="Usuń">✖</button>
    `;
    wrap.appendChild(row);
  }

  function addCalendarRow(url = "", owner = "", isWorkBusy = false) {
    const wrap = $("#calendars-rows-wrap");
    if (!wrap) return;
    const adults = window.AlfredHousehold?.adults?.() || [{ id: "przemek", display_name: "Przemek" }, { id: "marta", display_name: "Marta" }];
    const adultOpts = adults
      .map((m) => `<option value="${esc(m.id)}" ${owner === m.id && !isWorkBusy ? "selected" : ""}>🔐 ${esc(m.display_name)}</option>`)
      .join("");
    const row = document.createElement("div");
    row.className = "kv-edit-row";
    row.innerHTML = `
      <select class="select-sm cal-owner-in" style="width:130px">
        <option value="" ${!owner && !isWorkBusy ? "selected" : ""}>🏠 Wspólny</option>
        ${adultOpts}
        <option value="work_busy" ${isWorkBusy ? "selected" : ""}>💼 Praca (busy)</option>
      </select>
      <input type="text" class="cal-url-in" value="${esc(url)}" placeholder="https://…/calendar.ics" />
      <button type="button" class="btn btn-secondary btn-xs" data-test-cal-row="1" title="Sprawdź i podejrzyj wydarzenia">🧪 Test</button>
      <button type="button" class="btn btn-danger btn-xs" data-rm-edit-row="1" title="Usuń">✖</button>
    `;
    wrap.appendChild(row);
  }

  ext.loadPlacesAndCalendars = async function loadPlacesAndCalendars() {
    const pWrap = $("#places-rows-wrap");
    const cWrap = $("#calendars-rows-wrap");
    if (!pWrap && !cWrap) return;
    try {
      const data = await apiJson("/api/proactive/places-calendars");
      if (pWrap) {
        pWrap.innerHTML = "";
        const places = data.known_places || [];
        if (places.length) places.forEach((p) => addPlaceRow(p.name, p.minutes));
        else addPlaceRow("", 15);
      }
      if ($("#places-default-min")) $("#places-default-min").value = String(data.default_travel_minutes ?? 20);
      if ($("#places-buffer-min")) $("#places-buffer-min").value = String(data.departure_buffer_minutes ?? 10);
      if ($("#places-provider")) $("#places-provider").value = data.travel_provider || "static";
      if (cWrap) {
        cWrap.innerHTML = "";
        const cals = data.calendars || [];
        if (cals.length) cals.forEach((c) => addCalendarRow(c.url, c.owner, c.is_work_busy));
        else addCalendarRow("", "", false);
      }
    } catch {}
  };

  async function runMorningBriefing(speak) {
    const box = $("#proactive-briefing-box");
    if (!box) return;
    box.classList.remove("hidden");
    box.innerHTML = `<div class="alert alert-info">⏳ Przygotowuję poranny briefing${speak ? " i syntetyzuję głos TTS" : ""}…</div>`;
    try {
      const res = await apiJson("/api/proactive/briefing", {
        method: "POST",
        body: JSON.stringify({ speaker: window.AlfredAuth?.getCurrentUserId?.() || window.AlfredHousehold?.primaryAdultId?.() || "przemek", speak: !!speak }),
      });
      if (res.wav_b64) {
        audioQueue.unlock();
        audioQueue.stop();
        audioQueue.enqueueBase64Wav(res.wav_b64);
      }
      box.innerHTML = `<div class="alert alert-ok">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
          <strong>☀️ Poranny briefing Alfreda</strong>
          <span class="muted-note">${res.upcoming_count} spotkań • ${res.digests_count} spraw z czatów${res.tts_latency_ms ? ` • TTS ${res.tts_latency_ms} ms` : ""}</span>
        </div>
        <div class="mt-8" style="white-space:pre-wrap">${esc(res.text)}</div>
      </div>`;
    } catch (err) {
      box.innerHTML = `<div class="alert alert-err">Błąd briefingu: ${esc(err.message)}</div>`;
    }
  }

  // -------------------------------------------------------------------------
  // 14. Local Assets + Selective Single-Archive Backup & Restore (Config Tab)
  // -------------------------------------------------------------------------
  let backupOverviewCache = null;
  let backupJobPollTimer = null;

  function _getSelectedBackupComponents() {
    const boxes = Array.from(document.querySelectorAll("input.bk-comp-cb"));
    return boxes.filter((b) => b.checked).map((b) => b.value);
  }

  function _updateBackupCliPreview() {
    const pre = $("#bk-cli-preview");
    if (!pre) return;
    const comps = _getSelectedBackupComponents();
    const parts = ["./deploy/alfred-vm/tools/alfred_backup.sh", "create"];
    if (comps.length) parts.push("--include", comps.join(","));
    if ($("#bk-opt-secrets") && !$("#bk-opt-secrets").checked) parts.push("--no-secrets");
    if ($("#bk-opt-bridges") && !$("#bk-opt-bridges").checked) parts.push("--no-bridge-state");
    if ($("#bk-opt-thumbs")?.checked) parts.push("--include-thumbs");
    const tag = ($("#bk-opt-tag")?.value || "").trim().replace(/[^a-zA-Z0-9_-]+/g, "-");
    if (tag) parts.push("--tag", tag);
    pre.textContent = parts.join(" ");
  }

  function _renderAssetsSummary(assets) {
    const pill = $("#assets-status-pill");
    const bar = $("#assets-stats-bar");
    if (!assets || !bar) return;
    const cats = assets.categories || {};
    const cached = assets.archived_media_cached ?? 0;
    const unique = assets.archived_media_unique ?? 0;
    const pending = assets.archived_media_pending ?? 0;
    if (pill) {
      pill.textContent = `${assets.total_files ?? 0} plików • ${assets.total_mib ?? 0} MiB`;
      pill.className = pending > 0 ? "pill pill-warn" : "pill pill-ok";
    }
    bar.innerHTML = [
      `<span class="pill pill-blue">🖼️ Zdjęcia czatów: ${cats.chats?.files ?? 0} (${cats.chats?.size_mib ?? 0} MiB)</span>`,
      `<span class="pill pill-ok">🧾 Paragony: ${cats.receipts?.files ?? 0} (${cats.receipts?.size_mib ?? 0} MiB)</span>`,
      `<span class="pill pill-muted">🎙️ Głosówki: ${cats.voice?.files ?? 0} (${cats.voice?.size_mib ?? 0} MiB)</span>`,
      `<span class="pill pill-muted">🔍 Miniatury: ${cats.thumbs?.files ?? 0} (${cats.thumbs?.size_mib ?? 0} MiB)</span>`,
      `<span class="pill ${pending > 0 ? "pill-warn" : "pill-ok"}">📦 Pokrycie zdjęć archiwum: ${cached}/${unique}${pending > 0 ? ` (brak: ${pending})` : " (100%)"}</span>`,
    ].join("");
  }

  function _renderBackupComponentsGrid(components) {
    const grid = $("#backup-components-grid");
    if (!grid) return;
    const prevChecked = new Set(_getSelectedBackupComponents());
    const usePrev = prevChecked.size > 0;
    grid.innerHTML = (components || [])
      .map((c) => {
        const checked = usePrev ? prevChecked.has(c.id) : !!c.default_selected;
        const sizeLbl = c.size_mib >= 0.05 ? `${c.size_mib} MiB` : `${Math.round((c.size_bytes || 0) / 1024)} KB`;
        const secTag = c.contains_secrets ? ' <span class="pill pill-warn" style="font-size:10px;padding:1px 5px">🔐 sekrety</span>' : "";
        return `<label class="card" style="padding:8px 10px;margin:0;cursor:pointer;display:flex;gap:8px;align-items:flex-start;border:1px solid var(--border)">
          <input type="checkbox" class="bk-comp-cb" value="${esc(c.id)}" ${checked ? "checked" : ""} style="margin-top:3px" />
          <div style="min-width:0;flex:1">
            <div style="font-weight:600;font-size:13px">${esc(c.label)}${secTag}</div>
            <div class="muted-note" style="font-size:11px;margin-top:2px">${esc(c.description)}</div>
            <div class="muted-note" style="font-size:11px;margin-top:4px;color:var(--accent)">Elementów: <strong>${c.items_count ?? 0}</strong> • ~${sizeLbl}</div>
          </div>
        </label>`;
      })
      .join("");
    _updateBackupCliPreview();
  }

  function _renderHostArchivesTable(archives) {
    const tbody = $("#backup-archives-tbody");
    if (!tbody) return;
    if (!archives || !archives.length) {
      tbody.innerHTML = `<tr><td colspan="5" class="muted-note">Brak zapisanych archiwów na hoście. Utwórz pierwszy backup powyżej lub z terminala (<code>alfred_backup.sh create</code>).</td></tr>`;
      return;
    }
    tbody.innerHTML = archives
      .map((a) => {
        const comps = (a.components || []).map((c) => `<span class="pill pill-muted" style="font-size:11px;padding:1px 6px">${esc(c)}</span>`).join(" ");
        const secBadge = a.includes_secrets ? ' <span class="pill pill-warn" style="font-size:10px;padding:1px 5px" title="Zawiera sekrety / sesje">🔐</span>' : "";
        const tagBadge = a.tag ? ` <span class="pill pill-blue" style="font-size:10px;padding:1px 5px">${esc(a.tag)}</span>` : "";
        const fn = esc(a.filename);
        const dlUrl = `/api/backup/archive/download?file=${encodeURIComponent(a.filename)}`;
        return `<tr data-bk-file="${fn}">
          <td style="white-space:nowrap">${fmtTime(a.created_at || a.mtime)}</td>
          <td><code>${fn}</code>${tagBadge}${secBadge}<div class="muted-note" style="font-size:11px">${a.total_payload_files ?? 0} plików</div></td>
          <td><div class="dbg-pills">${comps || '<span class="muted-note">—</span>'}</div></td>
          <td style="white-space:nowrap"><strong>${a.size_mib ?? 0} MiB</strong></td>
          <td style="white-space:nowrap">
            <div class="btn-row" style="gap:4px">
              <a href="${dlUrl}" class="btn btn-secondary btn-sm" download title="Pobierz archiwum .tar.gz">⬇️</a>
              <button type="button" class="btn btn-secondary btn-sm" data-bk-inspect="${fn}" title="Zweryfikuj sumy SHA-256">🔍</button>
              <button type="button" class="btn btn-primary btn-sm" data-bk-restore-open="${fn}" title="Przywróć selektywnie">♻️ Przywróć</button>
              <button type="button" class="btn btn-danger btn-sm" data-bk-delete="${fn}" title="Usuń archiwum z hosta">🗑️</button>
            </div>
          </td>
        </tr>`;
      })
      .join("");
  }

  function _openArchiveRestoreDrawer(filename) {
    const panel = $("#bk-restore-panel");
    if (!panel) return;
    const arch = (backupOverviewCache?.archives || []).find((x) => x.filename === filename);
    const comps = arch?.components || [];
    const compLabels = Object.fromEntries((backupOverviewCache?.components || []).map((c) => [c.id, c.label]));
    const checks = comps
      .map(
        (cid) => `<label style="display:inline-flex;align-items:center;gap:5px;padding:4px 8px;border:1px solid var(--border);border-radius:6px;cursor:pointer">
          <input type="checkbox" class="bk-restore-cb" value="${esc(cid)}" checked />
          <span>${esc(compLabels[cid] || cid)}</span>
        </label>`
      )
      .join("");
    panel.innerHTML = `<div class="alert alert-info" data-restore-file="${esc(filename)}">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
        <strong>♻️ Selektywne przywracanie z archiwum: <code>${esc(filename)}</code></strong>
        <button type="button" class="btn btn-secondary btn-sm" id="btn-bk-restore-close">✕ Zamknij</button>
      </div>
      <div class="mt-8">Wybierz komponenty do przywrócenia:</div>
      <div class="dbg-pills mt-4" style="gap:6px">${checks || '<span class="muted-note">Brak komponentów</span>'}</div>
      <div class="btn-row mt-8" style="flex-wrap:wrap;gap:10px;align-items:center">
        <label>Tryb:
          <select id="bk-restore-mode">
            <option value="merge">Scal (merge — bezpiecznie dopisuje brakujące, nie kasuje istniejących)</option>
            <option value="replace">Nadpisz (replace — zastępuje wyłącznie wybrane komponenty)</option>
          </select>
        </label>
        <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer">
          <input type="checkbox" id="bk-restore-secrets" />
          <span>🔐 Przywróć sekrety (.env)</span>
        </label>
        <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer">
          <input type="checkbox" id="bk-restore-bridges" checked />
          <span>🔌 Odtwórz sesje mostków</span>
        </label>
      </div>
      <div class="btn-row mt-8">
        <button type="button" class="btn btn-secondary btn-sm" id="btn-bk-restore-preview">🔎 Podgląd (dry-run)</button>
        <button type="button" class="btn btn-danger btn-sm" id="btn-bk-restore-apply">⚠️ Przywróć wybrane komponenty</button>
      </div>
      <div id="bk-restore-result" class="mt-8"></div>
    </div>`;
  }

  async function _pollBackupJob() {
    if (backupJobPollTimer) clearTimeout(backupJobPollTimer);
    const box = $("#bk-create-status");
    try {
      const j = await apiJson("/api/backup/archive/status");
      if (j.running) {
        if (box) box.innerHTML = `<div class="alert alert-info">⏳ ${esc(j.detail || "Tworzenie archiwum…")}</div>`;
        backupJobPollTimer = setTimeout(_pollBackupJob, 1200);
        return;
      }
      if (j.status === "done" && j.result) {
        const r = j.result;
        if (box) {
          box.innerHTML = `<div class="alert alert-ok">✅ Zapisano na hoście: <code>${esc(r.filename)}</code> (${r.size_mib} MiB • ${(r.components || []).length} komponentów).
            <a href="/api/backup/archive/download?file=${encodeURIComponent(r.filename)}" class="btn btn-secondary btn-sm" style="margin-left:8px" download>⬇️ Pobierz</a></div>`;
        }
        showToast(`Utworzono backup: ${r.filename}`);
        ext.loadBackupStatus();
      } else if (j.status === "error") {
        if (box) box.innerHTML = `<div class="alert alert-err">❌ Błąd tworzenia backupu: ${esc(j.error || j.detail || "nieznany błąd")}</div>`;
      }
    } catch {}
  }

  ext.loadBackupStatus = async function loadBackupStatus() {
    const pill = $("#backup-status-pill");
    const bar = $("#backup-stats-bar");
    if (!bar) return;
    try {
      const [st, ov] = await Promise.all([
        apiJson("/api/backup/status"),
        apiJson("/api/backup/components").catch(() => null),
      ]);
      const c = st.counts || {};
      if (pill) {
        pill.textContent = `PG: ${st.postgres_size_mib} MiB • Assety: ${st.assets_size_mib ?? 0} MiB • Archiwa: ${st.host_archives_count ?? 0}`;
        pill.className = "pill pill-ok";
      }
      bar.innerHTML = [
        `<span class="pill pill-blue">👥 Osoby: ${c.persons ?? 0}</span>`,
        `<span class="pill pill-muted">🔐 Zakresy: ${c.chat_scope_overrides ?? 0}</span>`,
        `<span class="pill pill-muted">🧠 L1: ${c.memory_l1 ?? 0} • L2: ${c.memory_l2 ?? 0} • L3: ${c.memory_l3 ?? 0}</span>`,
        `<span class="pill pill-muted">💬 Wiadomości: ${c.messages_archive ?? 0}</span>`,
        `<span class="pill pill-muted">🎙️ Biometria: ${((st.voiceprints_size_bytes || 0) / 1024).toFixed(0)} KB</span>`,
        `<span class="pill pill-ok">🗄️ Archiwa na hoście: ${st.host_archives_count ?? 0}</span>`,
      ].join("");
      if (ov) {
        backupOverviewCache = ov;
        _renderAssetsSummary(ov.assets);
        _renderBackupComponentsGrid(ov.components);
        _renderHostArchivesTable(ov.archives);
        if (ov.job?.running) _pollBackupJob();
      }
    } catch {}
  };

  // -------------------------------------------------------------------------
  // 15. Audit Privacy Summary, Live PII Tester & Colorized Log Export
  // -------------------------------------------------------------------------
  ext.loadAuditSummary = async function loadAuditSummary() {
    const pills = $("#audit-summary-pills");
    if (!pills) return;
    try {
      const s = await apiJson("/api/audit/summary");
      pills.innerHTML = [
        `<span class="pill pill-ok">🏠 Lokalnie 24h: ${s.local_pct_24h}% (${s.local_turns_24h})</span>`,
        `<span class="pill pill-blue">☁️ Gemini 24h: ${s.cloud_calls_24h} (7d: ${s.cloud_calls_7d})</span>`,
        `<span class="pill ${s.cloud_blocked_7d > 0 ? "pill-warn" : "pill-muted"}">🛑 Zablok. egress 7d: ${s.cloud_blocked_7d}</span>`,
        `<span class="pill pill-muted">📦 Wysłano 7d: ${(s.cloud_bytes_7d / 1024).toFixed(1)} KB</span>`,
        `<span class="pill pill-muted">🏠 Akcje HA 7d: ${s.ha_actions_7d} (U19 blok: ${s.ha_blocked_7d})</span>`,
      ].join("");
    } catch {}
  };

  ext.renderColorizedLogs = function renderColorizedLogs(lines) {
    return lines
      .map((ln) => {
        const up = ln.toUpperCase();
        let cls = "is-info";
        if (/\b(ERROR|ERR|FATAL|CRITICAL|TRACEBACK|EXCEPTION)\b/.test(up)) cls = "is-err";
        else if (/\b(WARN|WRN|WARNING|TIMEOUT)\b/.test(up)) cls = "is-warn";
        else if (/\b(READY|HEALTHY|SUCCESS|CONNECTED|PAIRED)\b/.test(up)) cls = "is-ok";
        return `<span class="log-line ${cls}">${esc(ln)}</span>`;
      })
      .join("\n");
  };

  async function runPiiTester() {
    const text = ($("#pii-test-input")?.value || "").trim();
    const out = $("#pii-test-output");
    if (!text) return showToast("Wpisz zdanie do testu maskowania PII", true);
    try {
      const r = await apiJson("/api/audit/test-pii", { method: "POST", body: JSON.stringify({ text }) });
      const hlScrubbed = esc(r.scrubbed).replace(/(&lt;[A-Z_]+(?:_\d+)?&gt;|\[[A-Z_]+(?:_\d+)?\])/g, '<span class="pii-tag-hl">$1</span>');
      const itemsHtml = (r.items || []).length
        ? `<div class="dbg-pills mt-8">${r.items.map((x) => `<span class="pill pill-warn"><code>${esc(x.placeholder)}</code> ← ${esc(x.original)}</span>`).join("")}</div>`
        : '<div class="muted-note mt-8">Brak wrażliwych danych PII wykrytych w tekście (imiona/relacje są dozwolone zgodnie z polityką Alfreda).</div>';
      out.innerHTML = `
        <div class="pii-diff-grid">
          <div class="subcard"><div class="dbg-sec-title">Przed (tekst wejściowy)</div><div>${esc(r.original)}</div></div>
          <div class="subcard"><div class="dbg-sec-title">Po anonimizacji (do Gemini • ${r.latency_ms} ms)</div><div>${hlScrubbed}</div></div>
        </div>${itemsHtml}`;
    } catch (err) {
      out.innerHTML = `<div class="alert alert-err">Błąd testu PII: ${esc(err.message)}</div>`;
    }
  }

  // -------------------------------------------------------------------------
  // 16. Extended Command Palette (Ctrl+K) Quick Actions
  // -------------------------------------------------------------------------
  ext.extraPaletteItems = function extraPaletteItems() {
    return [
      { icon: "🧠", title: "Uruchom Dreaming: L2 → L3 + KG", sub: "Pamięć → Dreaming • Gemma-4-12B", run: () => { switchTab("memory", "dreaming"); $("#btn-dream-l2-l3")?.click(); } },
      { icon: "➕", title: "Zapamiętaj stały fakt L3", sub: "Pamięć → Skrzynka wiedzy • pgvector", run: () => { switchTab("memory", "inbox"); ext.openManualL3Modal(); } },
      { icon: "🔎", title: "Otwórz RAG Playground (test wyszukiwania)", sub: "Pamięć → RAG • 0 zapytań LLM", run: () => { switchTab("memory", "rag"); setTimeout(() => $("#rag-test-q")?.focus(), 80); } },
      { icon: "🧪", title: "Uruchom testy dymne (Golden Prompts)", sub: "System → Stan i Telemetria • 8 sprawdzeń, 0 Gemini", run: () => { switchTab("system", "telemetry"); setTimeout(() => runSmokeTestsUI(), 120); } },
      { icon: "☀️", title: "Wygeneruj Poranny briefing", sub: "Dzień i Proaktywność • Co dzisiaj mamy?", run: () => { switchTab("proactive", "today"); setTimeout(() => runMorningBriefing(false), 120); } },
      { icon: "🎬", title: "Tryb domu HA: Kino (fallback Signal)", sub: "Dzień i Proaktywność", run: () => apiJson("/api/proactive/house-mode", { method: "POST", body: JSON.stringify({ mode: "movie" }) }).then(() => showToast("Ustawiono tryb domu: movie (Kino)")) },
      { icon: "☀️", title: "Tryb domu HA: Dzień (głos OK)", sub: "Dzień i Proaktywność", run: () => apiJson("/api/proactive/house-mode", { method: "POST", body: JSON.stringify({ mode: "day" }) }).then(() => showToast("Ustawiono tryb domu: day (Dzień)")) },
      { icon: "🥂", title: "Obecność HPS: Goście na 3 h", sub: "Tymczasowe nadpisanie TTL", run: () => applyPresenceOverride({ mode: "GUESTS", duration_minutes: 180, reason: "Ctrl+K Goście" }) },
      { icon: "🔕", title: "Przełącz strefę prywatną: biuro", sub: "Redis • 0 nagrywania i chmury", run: () => apiJson("/api/privacy/zone", { method: "POST", body: JSON.stringify({ zone: "biuro", enabled: true }) }).then(() => showToast("Włączono tryb prywatny w strefie: biuro")) },
      { icon: "📊", title: "Biometria: Macierz podobieństwa głosów", sub: "Ludzie i Głos → Jakość i Macierz • Outliery WAV", run: () => switchTab("persons", "quality") },
      { icon: "📟", title: "Logi kontenera: orchestrator", sub: "System → Audyt i Logi", run: () => { switchTab("system", "audit"); dockerLogsRawCache = ""; setTimeout(() => loadDockerLogs("orchestrator"), 80); } },
      { icon: "📟", title: "Logi kontenera: audio-gateway", sub: "System → Audyt i Logi", run: () => { switchTab("system", "audit"); dockerLogsRawCache = ""; setTimeout(() => loadDockerLogs("audio-gateway"), 80); } },
      { icon: "📟", title: "Logi kontenera: mautrix-meta (Messenger)", sub: "System → Audyt i Logi", run: () => { switchTab("system", "audit"); dockerLogsRawCache = ""; setTimeout(() => loadDockerLogs("mautrix-meta"), 80); } },
      { icon: "💾", title: "Pobierz snapshot konfiguracji JSON", sub: "System → Konfiguracja i Backup • Bez sekretów", run: () => { window.location.href = "/api/backup/export"; } },
    ];
  };

  // -------------------------------------------------------------------------
  // Tab lifecycle hook called by app.js refreshActiveTab()
  // -------------------------------------------------------------------------
  ext.onTabLoad = function onTabLoad(tab) {
    if (tab === "system") {
      const sub = (typeof activeSubtabs === "object" && activeSubtabs.system) || "telemetry";
      if (sub === "telemetry") ext.loadSystemTelemetry();
      else if (sub === "backup") ext.loadBackupStatus();
      else if (sub === "audit") ext.loadAuditSummary();
    } else if (tab === "memory") {
      const sub = (typeof activeSubtabs === "object" && activeSubtabs.memory) || "inbox";
      if (sub === "inbox") ext.loadKnowledgeInbox();
    } else if (tab === "persons") {
      const sub = (typeof activeSubtabs === "object" && activeSubtabs.persons) || "directory";
      if (sub === "discovery") ext.loadPersonMatchSuggestions();
    } else if (tab === "proactive") {
      const sub = (typeof activeSubtabs === "object" && activeSubtabs.proactive) || "today";
      if (sub === "today") ext.loadPresenceStatus();
      else if (sub === "zones") ext.loadAudioZones();
      else if (sub === "places") ext.loadPlacesAndCalendars();
    }
  };

  // -------------------------------------------------------------------------
  // Event Wiring
  // -------------------------------------------------------------------------
  document.addEventListener("DOMContentLoaded", () => {
    // Homepage quick ask & shortcuts
    $("#home-quick-ask-form")?.addEventListener("submit", (e) => {
      e.preventDefault();
      const inp = $("#home-quick-ask-input");
      const q = (inp?.value || "").trim();
      if (!q) return;
      inp.value = "";
      switchTab("chat");
      setTimeout(() => {
        if ($("#chat-input")) $("#chat-input").value = "";
        sendChatMessage(q).catch((err) => showToast(err.message, true));
      }, 60);
    });
    const runHomeBriefing = async (speak) => {
      const box = $("#home-briefing-box");
      if (!box) return;
      box.classList.remove("hidden");
      box.innerHTML = `<div class="alert alert-info">⏳ Przygotowuję poranny briefing${speak ? " + TTS" : ""}…</div>`;
      try {
        const res = await apiJson("/api/proactive/briefing", {
          method: "POST",
          body: JSON.stringify({ speaker: window.AlfredAuth?.getCurrentUserId?.() || window.AlfredHousehold?.primaryAdultId?.() || "przemek", speak: !!speak }),
        });
        if (res.wav_b64) { audioQueue.unlock(); audioQueue.stop(); audioQueue.enqueueBase64Wav(res.wav_b64); }
        box.innerHTML = `<div class="alert alert-ok"><strong>☀️ Poranny briefing:</strong><div class="mt-4" style="white-space:pre-wrap">${esc(res.text)}</div></div>`;
      } catch (err) {
        box.innerHTML = `<div class="alert alert-err">${esc(err.message)}</div>`;
      }
    };
    $("#btn-home-briefing")?.addEventListener("click", () => runHomeBriefing(false));
    $("#btn-home-briefing-speak")?.addEventListener("click", () => runHomeBriefing(true));
    $("#btn-home-add-l3")?.addEventListener("click", () => ext.openManualL3Modal());
    $("#btn-home-smoke")?.addEventListener("click", () => {
      switchTab("system", "telemetry");
      setTimeout(() => runSmokeTestsUI(), 140);
    });

    $("#btn-telemetry-refresh")?.addEventListener("click", () => {
      ext.loadSystemTelemetry();
      ext.loadAudioZones();
    });
    $("#btn-run-smoke-tests")?.addEventListener("click", () => runSmokeTestsUI());

    // HPS manual override form
    $("#btn-hps-ov-apply")?.addEventListener("click", () =>
      applyPresenceOverride({
        mode: $("#hps-ov-mode")?.value || "GUESTS",
        duration_minutes: Number($("#hps-ov-mins")?.value || 60),
        remote_audience: !!$("#hps-ov-remote")?.checked,
        private_mode: !!$("#hps-ov-private")?.checked,
        reason: "Panel admina",
      }).catch((e) => showToast(e.message, true))
    );

    // Knowledge Inbox, Filtered Bulk Actions & Manual L3 Fact (explicit "Szukaj"; quick date pills apply immediately)
    $("#btn-inbox-refresh")?.addEventListener("click", () => ext.loadKnowledgeInbox());
    const inboxSearchBar = window.AlfredListKit?.wireExplicitSearchBar
      ? window.AlfredListKit.wireExplicitSearchBar({
          controls: ["#inbox-f-date-from", "#inbox-f-date-to", "#inbox-f-scope", "#inbox-f-category", "#inbox-f-date-src", "#inbox-f-conf", "#inbox-f-q"],
          button: "#btn-inbox-filter-apply",
          target: "#inbox-unconf-list",
          label: "⏳ Wyszukiwanie faktów L3…",
          onSearch: () => ext.loadKnowledgeInbox(),
        })
      : { clearDirty: () => {} };
    if (!window.AlfredListKit?.wireExplicitSearchBar) {
      $("#btn-inbox-filter-apply")?.addEventListener("click", () => ext.loadKnowledgeInbox());
    }
    $("#btn-inbox-filter-reset")?.addEventListener("click", () => {
      ["#inbox-f-date-from", "#inbox-f-date-to", "#inbox-f-scope", "#inbox-f-category", "#inbox-f-date-src", "#inbox-f-conf", "#inbox-f-q"].forEach((sel) => {
        if ($(sel)) $(sel).value = "";
      });
      inboxSearchBar.clearDirty();
      if (window.AlfredListKit?.syncAllMultiFilters) window.AlfredListKit.syncAllMultiFilters();
      inboxSelectedFactIds.clear();
      ext.loadKnowledgeInbox();
    });
    $("#inbox-select-all")?.addEventListener("change", (e) => {
      const checked = !!e.target.checked;
      for (const id of inboxVisibleFactIds) {
        if (checked) inboxSelectedFactIds.add(id);
        else inboxSelectedFactIds.delete(id);
      }
      $$(".inbox-fact-chk").forEach((cb) => { cb.checked = checked; });
      hideInboxBulkPreview();
      updateInboxBulkControls();
    });
    $("#btn-inbox-bulk-confirm")?.addEventListener("click", () => previewInboxBulkAction("confirm"));
    $("#btn-inbox-bulk-delete")?.addEventListener("click", () => previewInboxBulkAction("delete"));
    document.addEventListener("change", (e) => {
      const cb = e.target?.closest?.(".inbox-fact-chk");
      if (!cb) return;
      const fid = Number(cb.dataset.inboxChkId);
      if (cb.checked) inboxSelectedFactIds.add(fid);
      else inboxSelectedFactIds.delete(fid);
      hideInboxBulkPreview();
      updateInboxBulkControls();
    });
    $("#btn-open-manual-l3")?.addEventListener("click", () => ext.openManualL3Modal());
    $("#btn-manual-l3-close")?.addEventListener("click", () => $("#manual-l3-modal")?.classList.add("hidden"));
    $("#btn-manual-l3-cancel")?.addEventListener("click", () => $("#manual-l3-modal")?.classList.add("hidden"));
    $("#manual-l3-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const flags = $$(".ml3-flag:checked").map((x) => x.value);
        const factDate = ($("#ml3-fact-date")?.value || "").trim() || null;
        await apiJson("/api/memory/l3/create", {
          method: "POST",
          body: JSON.stringify({
            content: $("#ml3-content").value.trim(),
            category: $("#ml3-category").value,
            scope: $("#ml3-scope").value,
            owner_id: $("#ml3-owner").value,
            flags,
            fact_date: factDate,
          }),
        });
        $("#ml3-content").value = "";
        if ($("#ml3-fact-date")) $("#ml3-fact-date").value = "";
        $$(".ml3-flag").forEach((x) => { x.checked = false; });
        $("#manual-l3-modal")?.classList.add("hidden");
        showToast("Zapisano stały fakt L3 z wektorem pgvector");
        await loadMemory();
        await ext.loadKnowledgeInbox();
      } catch (err) {
        showToast(err.message, true);
      }
    });

    $("#btn-backfill-embeddings")?.addEventListener("click", async () => {
      const btn = $("#btn-backfill-embeddings");
      if (btn) btn.disabled = true;
      try {
        const r = await apiJson("/api/memory/backfill-embeddings", { method: "POST", body: JSON.stringify({ limit: 50 }) });
        showToast(`Dogenerowano wektory: L2=${r.l2_updated}, L3=${r.l3_updated} (${r.elapsed_ms} ms)`);
        await ext.loadKnowledgeInbox();
        if (activeTab === "memory") loadMemory().catch(() => {});
      } catch (err) {
        showToast(err.message, true);
      } finally {
        if (btn) btn.disabled = false;
      }
    });

    // RAG Playground
    $("#btn-rag-test-run")?.addEventListener("click", () => runRagPlayground());
    $("#rag-test-q")?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); runRagPlayground(); }
    });

    // Timeline & Thread Modals close
    $("#btn-timeline-close")?.addEventListener("click", () => $("#timeline-modal")?.classList.add("hidden"));
    $("#btn-thread-close")?.addEventListener("click", () => $("#chat-thread-modal")?.classList.add("hidden"));

    // Biometrics Matrix
    $("#btn-bio-matrix-refresh")?.addEventListener("click", () => ext.loadBiometricsMatrix());

    // Person Match Suggestions
    $("#btn-match-sug-refresh")?.addEventListener("click", () => ext.loadPersonMatchSuggestions());
    $("#btn-match-sug-accept-high")?.addEventListener("click", async () => {
      const high = matchSuggestionsCache.filter((s) => s.confidence >= 0.85);
      if (!high.length) return;
      let okCnt = 0;
      for (const s of high) {
        try {
          await apiJson("/api/persons/link-contact", {
            method: "POST",
            body: JSON.stringify({
              person_id: s.suggested_person_id,
              platform: s.platform,
              sender_id: s.sender_id,
              display_name: s.contact_name,
              phone: s.phone || "",
              remap_messages: false,
            }),
          });
          okCnt += 1;
        } catch {}
      }
      showToast(`Przypisano hurtowo ${okCnt} kontaktów`);
      await loadPersonsTab();
      await ext.loadPersonMatchSuggestions();
    });

    // Proactive Places & Calendars Editor + Morning Briefing
    $("#btn-places-add-row")?.addEventListener("click", () => addPlaceRow("", 15));
    $("#btn-cal-add-row")?.addEventListener("click", () => addCalendarRow("", "", false));
    $("#btn-places-save")?.addEventListener("click", async () => {
      try {
        const places = $$("#places-rows-wrap .kv-edit-row")
          .map((row) => ({
            name: row.querySelector(".place-name-in")?.value?.trim() || "",
            minutes: Number(row.querySelector(".place-min-in")?.value || 0),
          }))
          .filter((p) => p.name);
        await apiJson("/api/proactive/places/save", {
          method: "POST",
          body: JSON.stringify({
            places,
            default_travel_minutes: Number($("#places-default-min")?.value || 20),
            departure_buffer_minutes: Number($("#places-buffer-min")?.value || 10),
            travel_provider: $("#places-provider")?.value || "static",
          }),
        });
        $("#places-save-status").innerHTML = `<div class="alert alert-ok">✅ Zapisano ${places.length} znanych miejsc i przeładowano estymator dojazdu.</div>`;
        showToast("Zapisano znane miejsca i dojazd");
        loadProactiveTab(false).catch(() => {});
      } catch (err) {
        $("#places-save-status").innerHTML = `<div class="alert alert-err">${esc(err.message)}</div>`;
      }
    });
    $("#btn-cal-save")?.addEventListener("click", async () => {
      try {
        const calendars = $$("#calendars-rows-wrap .kv-edit-row")
          .map((row) => {
            const ov = row.querySelector(".cal-owner-in")?.value || "";
            return {
              url: row.querySelector(".cal-url-in")?.value?.trim() || "",
              owner: ov === "work_busy" ? "" : ov,
              is_work_busy: ov === "work_busy",
            };
          })
          .filter((c) => c.url);
        await apiJson("/api/proactive/calendars/save", { method: "POST", body: JSON.stringify({ calendars }) });
        $("#calendars-test-output").innerHTML = `<div class="alert alert-ok">✅ Zapisano ${calendars.length} kalendarzy ICS do .env.</div>`;
        showToast("Zapisano kalendarze ICS");
        loadProactiveTab(true).catch(() => {});
      } catch (err) {
        $("#calendars-test-output").innerHTML = `<div class="alert alert-err">${esc(err.message)}</div>`;
      }
    });
    $("#btn-proactive-briefing")?.addEventListener("click", () => runMorningBriefing(false));
    $("#btn-proactive-briefing-speak")?.addEventListener("click", () => runMorningBriefing(true));

    // Selective Backup & Local Assets handlers
    const _runAssetsSync = async (limit) => {
      const box = $("#assets-sync-status");
      if (box) box.innerHTML = `<div class="alert alert-info">⏳ Pobieranie brakujących zdjęć z czatów na dysk lokalny (limit: ${limit})…</div>`;
      try {
        const r = await apiJson("/api/assets/sync", { method: "POST", body: JSON.stringify({ limit }) });
        if (box) {
          box.innerHTML = `<div class="alert alert-ok">✅ Zbuforowano lokalnie: <strong>${r.downloaded}</strong> nowych zdjęć (${r.downloaded_mib} MiB), już obecne na dysku: ${r.already_cached}, pozostało: ${r.remaining}, błędów: ${r.failed}.</div>`;
        }
        if (r.assets) _renderAssetsSummary(r.assets);
        showToast(`Zbuforowano lokalnie zdjęć: ${r.downloaded}`);
      } catch (err) {
        if (box) box.innerHTML = `<div class="alert alert-err">❌ Błąd synchronizacji assetów: ${esc(err.message)}</div>`;
      }
    };
    $("#btn-assets-sync-200")?.addEventListener("click", () => _runAssetsSync(200));
    $("#btn-assets-sync-all")?.addEventListener("click", () => _runAssetsSync(2000));
    $("#btn-assets-refresh")?.addEventListener("click", () => ext.loadBackupStatus());
    $("#btn-bk-archives-refresh")?.addEventListener("click", () => ext.loadBackupStatus());

    $("#backup-components-grid")?.addEventListener("change", (e) => {
      if (e.target?.classList?.contains("bk-comp-cb")) _updateBackupCliPreview();
    });
    $("#bk-opt-secrets")?.addEventListener("change", _updateBackupCliPreview);
    $("#bk-opt-bridges")?.addEventListener("change", _updateBackupCliPreview);
    $("#bk-opt-thumbs")?.addEventListener("change", _updateBackupCliPreview);
    $("#bk-opt-tag")?.addEventListener("input", _updateBackupCliPreview);

    $("#btn-bk-copy-cli")?.addEventListener("click", async () => {
      const cmd = $("#bk-cli-preview")?.textContent || "";
      if (!cmd) return;
      try {
        await navigator.clipboard.writeText(cmd);
        showToast("Skopiowano polecenie CLI do schowka");
      } catch {
        showToast("Nie udało się skopiować polecenia", true);
      }
    });

    $("#btn-bk-create-archive")?.addEventListener("click", async () => {
      const comps = _getSelectedBackupComponents();
      const box = $("#bk-create-status");
      if (!comps.length) {
        showToast("Zaznacz przynajmniej jeden komponent backupu", true);
        return;
      }
      if (box) box.innerHTML = `<div class="alert alert-info">⏳ Uruchamianie tworzenia archiwum (${comps.length} komponentów)…</div>`;
      try {
        const res = await apiJson("/api/backup/archive/create", {
          method: "POST",
          body: JSON.stringify({
            components: comps,
            tag: ($("#bk-opt-tag")?.value || "").trim(),
            include_secrets: !!$("#bk-opt-secrets")?.checked,
            include_bridge_state: !!$("#bk-opt-bridges")?.checked,
            include_thumbs: !!$("#bk-opt-thumbs")?.checked,
          }),
        });
        if (res.already_running) {
          showToast("Tworzenie backupu już trwa w tle");
        }
        _pollBackupJob();
      } catch (err) {
        if (box) box.innerHTML = `<div class="alert alert-err">❌ ${esc(err.message)}</div>`;
      }
    });

    $("#bk-upload-archive-file")?.addEventListener("change", async (e) => {
      const f = e.target.files?.[0];
      e.target.value = "";
      if (!f) return;
      const box = $("#bk-create-status");
      if (box) box.innerHTML = `<div class="alert alert-info">⏳ Przesyłanie i weryfikacja SHA-256 archiwum <code>${esc(f.name)}</code>…</div>`;
      try {
        const resp = await fetch(`/api/backup/archive/upload?filename=${encodeURIComponent(f.name)}`, {
          method: "POST",
          headers: { "Content-Type": "application/gzip" },
          body: f,
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);
        if (box) box.innerHTML = `<div class="alert alert-ok">✅ Wgrano i zweryfikowano archiwum: <code>${esc(data.filename)}</code> (${data.size_mib} MiB).</div>`;
        showToast(`Wgrano archiwum: ${data.filename}`);
        await ext.loadBackupStatus();
        _openArchiveRestoreDrawer(data.filename);
      } catch (err) {
        if (box) box.innerHTML = `<div class="alert alert-err">❌ Błąd przesyłania archiwum: ${esc(err.message)}</div>`;
      }
    });

    // Backup JSON Import (Dry-run preview -> Confirm)
    $("#backup-import-file")?.addEventListener("change", async (e) => {
      const f = e.target.files?.[0];
      e.target.value = "";
      if (!f) return;
      const box = $("#backup-import-preview");
      try {
        const parsed = JSON.parse(await f.text());
        const prev = await apiJson("/api/backup/import", {
          method: "POST",
          body: JSON.stringify({ snapshot: parsed, confirm: false }),
        });
        pendingBackupSnapshot = parsed;
        box.innerHTML = `<div class="alert alert-info">
          <strong>Podgląd importu snapshotu:</strong> osoby: <strong>${prev.persons_count}</strong>, nadpisania zakresów: <strong>${prev.overrides_count}</strong>, klucze .env (bez sekretów): <strong>${(prev.config_keys || []).length}</strong>.
          <div class="btn-row mt-8">
            <button type="button" class="btn btn-primary btn-sm" id="btn-backup-import-confirm">✅ Potwierdź przywrócenie</button>
            <button type="button" class="btn btn-secondary btn-sm" id="btn-backup-import-cancel">Anuluj</button>
          </div>
        </div>`;
      } catch (err) {
        pendingBackupSnapshot = null;
        box.innerHTML = `<div class="alert alert-err">Błąd pliku snapshotu: ${esc(err.message)}</div>`;
      }
    });

    // Audit PII Tester + Log Copy/Download
    $("#btn-pii-test-run")?.addEventListener("click", () => runPiiTester());
    $("#pii-test-input")?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); runPiiTester(); }
    });
    $("#btn-copy-logs")?.addEventListener("click", async () => {
      const txt = $("#docker-logs-pre")?.textContent || "";
      try {
        await navigator.clipboard.writeText(txt);
        showToast("Skopiowano przefiltrowane logi do schowka");
      } catch {
        showToast("Nie udało się skopiować do schowka", true);
      }
    });
    $("#btn-download-logs")?.addEventListener("click", () => {
      const svc = $("#log-service")?.value || "alfred";
      const txt = $("#docker-logs-pre")?.textContent || "";
      const blob = new Blob([txt], { type: "text/plain;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `alfred-${svc}-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, "-")}.log`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1500);
    });

    // Delegated click handlers across dynamically rendered extension cards
    document.addEventListener("click", async (e) => {
      const t = e.target;

      const logChip = t.closest?.("[data-quick-log-svc]");
      if (logChip) {
        dockerLogsRawCache = "";
        $("#btn-load-logs")?.classList.remove("btn-search-dirty");
        const runLog = () => loadDockerLogs(logChip.dataset.quickLogSvc).catch((err) => showToast(err.message, true));
        if (window.AlfredListKit?.withLoading) {
          window.AlfredListKit.withLoading("#docker-logs-pre", runLog, { buttons: [logChip], isChip: true, label: "⏳ Pobieranie logów…", minMs: 160 });
        } else {
          runLog();
        }
        return;
      }

      const homeNav = t.closest?.("[data-home-nav]");
      if (homeNav) {
        switchTab(homeNav.dataset.homeNav);
        return;
      }
      const homeAtt = t.closest?.("[data-home-att-tab]");
      if (homeAtt) {
        const tab = homeAtt.dataset.homeAttTab;
        const sub = homeAtt.dataset.homeAttSubtab || null;
        switchTab(tab, sub);
        return;
      }
      const homeHa = t.closest?.("[data-home-ha-mode]");
      if (homeHa) {
        try {
          await apiJson("/api/proactive/house-mode", { method: "POST", body: JSON.stringify({ mode: homeHa.dataset.homeHaMode }) });
          showToast(`Ustawiono tryb domu HA: ${homeHa.dataset.homeHaMode}`);
          ext.loadHomeTab();
        } catch (err) {
          showToast(err.message, true);
        }
        return;
      }
      const homeDig = t.closest?.("[data-home-digest-done]");
      if (homeDig) {
        try {
          await apiJson("/api/proactive/digests/status", {
            method: "POST",
            body: JSON.stringify({ id: Number(homeDig.dataset.homeDigestDone), action: "done" }),
          });
          showToast("Oznaczono sprawę jako zrobioną");
          ext.loadHomeTab();
        } catch (err) {
          showToast(err.message, true);
        }
        return;
      }

      const cancelJobBtn = t.closest?.("[data-job-cancel-id]");
      if (cancelJobBtn) {
        e.preventDefault();
        e.stopPropagation();
        ext.cancelBackgroundJob({
          jobId: cancelJobBtn.dataset.jobCancelId || "",
          kind: cancelJobBtn.dataset.jobCancelKind || "",
          btnEl: cancelJobBtn,
        }).catch(() => {});
        return;
      }
      const cancelAllBtn = t.closest?.("[data-jobs-cancel-all]");
      if (cancelAllBtn) {
        e.preventDefault();
        e.stopPropagation();
        ext.cancelBackgroundJob({ cancelAll: true, btnEl: cancelAllBtn }).catch(() => {});
        return;
      }
      if (t.id === "btn-dreaming-cancel" || t.closest?.("#btn-dreaming-cancel")) {
        e.preventDefault();
        const b = $("#btn-dreaming-cancel");
        ext.cancelBackgroundJob({ kind: "dreaming", btnEl: b }).catch(() => {});
        return;
      }
      if (t.id === "btn-backfill-cancel" || t.closest?.("#btn-backfill-cancel")) {
        e.preventDefault();
        const b = $("#btn-backfill-cancel");
        ext.cancelBackgroundJob({ kind: "backfill", btnEl: b }).catch(() => {});
        return;
      }

      if (t.closest?.("[data-jobs-modal-close]")) {
        e.preventDefault();
        e.stopPropagation();
        const dt = $("#jobs-tray");
        if (dt) dt.open = false;
        return;
      }
      if (t.closest?.("[data-jobs-modal-clear]")) {
        e.preventDefault();
        e.stopPropagation();
        ext._clearJobsModalCompleted();
        showToast("🧹 Wyczyszczono wykonane zadania w modalu (historia w Administracji bez zmian)");
        return;
      }
      if (t.closest?.("[data-jobs-modal-restore]")) {
        e.preventDefault();
        e.stopPropagation();
        ext._restoreJobsModalCompleted();
        return;
      }

      const jobBtn = t.closest?.("[data-job-jump-tab]");
      if (jobBtn) {
        const dt = $("#jobs-tray");
        if (dt) dt.open = false;
        switchTab(jobBtn.dataset.jobJumpTab, jobBtn.dataset.jobJumpSubtab || null);
        return;
      }

      const hpsPreset = t.closest?.("[data-hps-preset]");
      if (hpsPreset) {
        applyPresenceOverride({
          mode: hpsPreset.dataset.hpsPreset,
          duration_minutes: Number(hpsPreset.dataset.hpsMins || 60),
          remote_audience: hpsPreset.dataset.hpsRemote === "1",
          private_mode: hpsPreset.dataset.hpsPrivate === "1",
          reason: hpsPreset.dataset.hpsReason || "Preset",
        }).catch((err) => showToast(err.message, true));
        return;
      }
      if (t.closest?.("[data-hps-clear]")) {
        applyPresenceOverride({ clear: true }).catch((err) => showToast(err.message, true));
        return;
      }

      const zTts = t.closest?.("[data-zone-test-tts]");
      if (zTts) {
        const z = zTts.dataset.zoneTestTts;
        zTts.disabled = true;
        try {
          const r = await apiJson("/api/audio/zones/announce", { method: "POST", body: JSON.stringify({ zone: z }) });
          if (r.wav_b64) { audioQueue.unlock(); audioQueue.enqueueBase64Wav(r.wav_b64); }
          showToast(`Wysłano test głosowy do strefy ${z} (${r.latency_ms} ms)`);
        } catch (err) {
          showToast(err.message, true);
        } finally {
          zTts.disabled = false;
        }
        return;
      }

      const zPriv = t.closest?.("[data-zone-toggle-priv]");
      if (zPriv) {
        try {
          await apiJson("/api/privacy/zone", {
            method: "POST",
            body: JSON.stringify({ zone: zPriv.dataset.zoneTogglePriv, enabled: zPriv.dataset.zonePrivNext === "1" }),
          });
          showToast(`Zmieniono tryb prywatny strefy ${zPriv.dataset.zoneTogglePriv}`);
          ext.loadAudioZones();
          if (activeTab === "overview") loadOverview().catch(() => {});
          if (activeTab === "home") ext.loadHomeTab();
        } catch (err) {
          showToast(err.message, true);
        }
        return;
      }

      const rfb = t.closest?.("[data-router-fb-target]");
      if (rfb) {
        rfb.disabled = true;
        try {
          const r = await apiJson("/api/router/feedback", {
            method: "POST",
            body: JSON.stringify({
              query: rfb.dataset.routerFbQ,
              expected_label: rfb.dataset.routerFbTarget,
              previous_label: rfb.dataset.routerFbPrev || "",
            }),
          });
          const bar = rfb.closest(".router-fb-bar");
          if (bar) {
            bar.querySelectorAll(".router-fb-btn").forEach((b) => b.classList.toggle("is-current", b === rfb));
          }
          showToast(`Zapisano korektę routera → ${r.expected_label} (nowa predykcja: ${r.new_prediction} ${Math.round(r.new_confidence * 100)}%)`);
        } catch (err) {
          showToast(err.message, true);
        } finally {
          rfb.disabled = false;
        }
        return;
      }

      if (t.id === "btn-inbox-bulk-exec" || t.closest?.("#btn-inbox-bulk-exec")) {
        executeInboxBulkAction();
        return;
      }
      if (t.id === "btn-inbox-bulk-cancel" || t.closest?.("#btn-inbox-bulk-cancel")) {
        hideInboxBulkPreview();
        return;
      }
      const inbDatePreset = t.closest?.("[data-inbox-date-preset]");
      if (inbDatePreset) {
        const p = inbDatePreset.dataset.inboxDatePreset;
        const isoDaysAgo = (d) => new Date(Date.now() - d * 86400 * 1000).toISOString().slice(0, 10);
        if (p === "all") {
          if ($("#inbox-f-date-from")) $("#inbox-f-date-from").value = "";
          if ($("#inbox-f-date-to")) $("#inbox-f-date-to").value = "";
        } else if (p === "last_1") {
          if ($("#inbox-f-date-from")) $("#inbox-f-date-from").value = isoDaysAgo(1);
          if ($("#inbox-f-date-to")) $("#inbox-f-date-to").value = "";
        } else if (p === "older_90") {
          if ($("#inbox-f-date-from")) $("#inbox-f-date-from").value = "";
          if ($("#inbox-f-date-to")) $("#inbox-f-date-to").value = isoDaysAgo(90);
        } else if (p === "older_30") {
          if ($("#inbox-f-date-from")) $("#inbox-f-date-from").value = "";
          if ($("#inbox-f-date-to")) $("#inbox-f-date-to").value = isoDaysAgo(30);
        } else if (p === "last_7") {
          if ($("#inbox-f-date-from")) $("#inbox-f-date-from").value = isoDaysAgo(7);
          if ($("#inbox-f-date-to")) $("#inbox-f-date-to").value = "";
        } else if (p === "last_30") {
          if ($("#inbox-f-date-from")) $("#inbox-f-date-from").value = isoDaysAgo(30);
          if ($("#inbox-f-date-to")) $("#inbox-f-date-to").value = "";
        }
        $$("[data-inbox-date-preset]").forEach((el) => {
          el.classList.toggle("is-active", el.dataset.inboxDatePreset === p);
        });
        $("#btn-inbox-filter-apply")?.classList.remove("btn-search-dirty");
        if (window.AlfredListKit?.withLoading) {
          window.AlfredListKit.withLoading("#inbox-unconf-list", () => ext.loadKnowledgeInbox(), { buttons: [inbDatePreset], isChip: true, label: "⏳ Filtrowanie faktów…", minMs: 160 });
        } else {
          ext.loadKnowledgeInbox();
        }
        return;
      }

      const inbAct = t.closest?.("[data-inbox-fact-act]");
      if (inbAct) {
        try {
          await apiJson("/api/memory/inbox/confirm-fact", {
            method: "POST",
            body: JSON.stringify({ fact_id: Number(inbAct.dataset.inboxFactId), action: inbAct.dataset.inboxFactAct }),
          });
          showToast(inbAct.dataset.inboxFactAct === "confirm" ? "Zatwierdzono fakt L3" : "Usunięto fakt L3");
          await ext.loadKnowledgeInbox();
          if (activeTab === "memory") loadMemory().catch(() => {});
        } catch (err) {
          showToast(err.message, true);
        }
        return;
      }

      const mrgBtn = t.closest?.("[data-inbox-merge-src]");
      if (mrgBtn) {
        try {
          await apiJson("/api/kg/entity/merge", {
            method: "POST",
            body: JSON.stringify({
              source_entity_id: Number(mrgBtn.dataset.inboxMergeSrc),
              target_entity_id: Number(mrgBtn.dataset.inboxMergeDst),
            }),
          });
          showToast("Scalono duplikaty encji w Grafie Wiedzy");
          await ext.loadKnowledgeInbox();
        } catch (err) {
          showToast(err.message, true);
        }
        return;
      }

      const dupIgnBtn = t.closest?.("[data-inbox-ignore-a]");
      if (dupIgnBtn) {
        try {
          await apiJson("/api/kg/duplicates/ignore", {
            method: "POST",
            body: JSON.stringify({
              entity_a_id: Number(dupIgnBtn.dataset.inboxIgnoreA),
              entity_b_id: Number(dupIgnBtn.dataset.inboxIgnoreB),
              reason: String(dupIgnBtn.dataset.inboxIgnoreReason || ""),
            }),
          });
          showToast("🙈 Zignorowano parę — nie będzie już sugerowana jako duplikat");
          await ext.loadKnowledgeInbox();
        } catch (err) {
          showToast(err.message, true);
        }
        return;
      }

      const unignBtn = t.closest?.("[data-inbox-unignore-a]");
      if (unignBtn) {
        try {
          await apiJson("/api/kg/duplicates/unignore", {
            method: "POST",
            body: JSON.stringify({
              entity_a_id: Number(unignBtn.dataset.inboxUnignoreA),
              entity_b_id: Number(unignBtn.dataset.inboxUnignoreB),
            }),
          });
          showToast("↩️ Przywrócono parę do sprawdzania duplikatów");
          await ext.loadKnowledgeInbox();
        } catch (err) {
          showToast(err.message, true);
        }
        return;
      }

      const tlBtn = t.closest?.("[data-open-timeline-person]");
      if (tlBtn) {
        ext.openTimeline({ personId: tlBtn.dataset.openTimelinePerson, query: tlBtn.dataset.openTimelineName || "" });
        return;
      }
      const tlFilt = t.closest?.("[data-tl-filter]");
      if (tlFilt) {
        timelineActiveKind = tlFilt.dataset.tlFilter;
        renderTimelineItems();
        return;
      }

      const thBtn = t.closest?.("[data-open-chat-thread]");
      if (thBtn) {
        ext.openChatThread({
          platform: thBtn.dataset.openChatThread,
          chatId: thBtn.dataset.chatId || "",
          chatName: thBtn.dataset.chatName || "",
        });
        return;
      }

      const threadIgnBtn = t.closest?.("[data-thread-ignore-id]");
      if (threadIgnBtn) {
        try {
          await apiJson("/api/memory/messages/ignore", {
            method: "POST",
            body: JSON.stringify({
              msg_ids: [Number(threadIgnBtn.dataset.threadIgnoreId)],
              ignore: threadIgnBtn.dataset.threadIgnoreVal === "1",
            }),
          });
          showToast(threadIgnBtn.dataset.threadIgnoreVal === "1" ? "Wiadomość wykluczona z L2/L3" : "Przywrócono wiadomość do L2/L3");
          if (currentThreadCtx) ext.openChatThread(currentThreadCtx);
        } catch (err) {
          showToast(err.message, true);
        }
        return;
      }

      const accMatch = t.closest?.("[data-accept-match-idx]");
      if (accMatch) {
        const s = matchSuggestionsCache[Number(accMatch.dataset.acceptMatchIdx)];
        if (!s) return;
        try {
          await apiJson("/api/persons/link-contact", {
            method: "POST",
            body: JSON.stringify({
              person_id: s.suggested_person_id,
              platform: s.platform,
              sender_id: s.sender_id,
              display_name: s.contact_name,
              phone: s.phone || "",
              remap_messages: true,
            }),
          });
          showToast(`Przypisano ${s.contact_name || s.sender_id} → ${s.suggested_display_name}`);
          await loadPersonsTab();
          await ext.loadPersonMatchSuggestions();
        } catch (err) {
          showToast(err.message, true);
        }
        return;
      }

      const clJump = t.closest?.("[data-goto-bio-cluster]");
      if (clJump) {
        switchTab("biometrics", "clusters");
        return;
      }

      if (t.closest?.("[data-rm-edit-row]")) {
        t.closest(".kv-edit-row")?.remove();
        return;
      }

      const testCal = t.closest?.("[data-test-cal-row]");
      if (testCal) {
        const row = testCal.closest(".kv-edit-row");
        const url = row?.querySelector(".cal-url-in")?.value?.trim() || "";
        const ov = row?.querySelector(".cal-owner-in")?.value || "";
        const spec = ov ? `${ov}:${url}` : url;
        const out = $("#calendars-test-output");
        if (out) out.innerHTML = '<div class="muted-note">⏳ Pobieram i parsuję plik .ics…</div>';
        try {
          const r = await apiJson("/api/proactive/calendars/test", { method: "POST", body: JSON.stringify({ spec }) });
          const prevLines = (r.preview || []).map((ev) => `• ${fmtTime(ev.start)} — <strong>${esc(ev.title)}</strong>${ev.location ? ` (${esc(ev.location)})` : ""}`).join("<br/>");
          out.innerHTML = `<div class="alert alert-ok">✅ Kalendarz OK (${r.latency_ms} ms): sparsowano <strong>${r.total_parsed}</strong> wydarzeń, nadchodzących: <strong>${r.upcoming_count}</strong>.${prevLines ? `<div class="mt-4">${prevLines}</div>` : ""}</div>`;
        } catch (err) {
          if (out) out.innerHTML = `<div class="alert alert-err">Błąd testu kalendarza: ${esc(err.message)}</div>`;
        }
        return;
      }

      const bkPresetBtn = t.closest("[data-bk-preset]");
      if (bkPresetBtn) {
        const pkey = bkPresetBtn.dataset.bkPreset;
        const pset = new Set(backupOverviewCache?.presets?.[pkey]?.components || []);
        if (pset.size) {
          document.querySelectorAll("input.bk-comp-cb").forEach((cb) => {
            cb.checked = pset.has(cb.value);
          });
          _updateBackupCliPreview();
        }
        return;
      }

      const bkInspBtn = t.closest("[data-bk-inspect]");
      if (bkInspBtn) {
        const fn = bkInspBtn.dataset.bkInspect;
        const panel = $("#bk-restore-panel");
        if (panel) panel.innerHTML = `<div class="alert alert-info">🔍 Weryfikowanie sum kontrolnych SHA-256 dla <code>${esc(fn)}</code>…</div>`;
        try {
          const r = await apiJson("/api/backup/archive/inspect", {
            method: "POST",
            body: JSON.stringify({ filename: fn, verify_checksums: true }),
          });
          const man = r.manifest || {};
          if (panel) {
            panel.innerHTML = `<div class="alert ${r.ok ? "alert-ok" : "alert-err"}">
              <strong>${r.ok ? "✅ Archiwum spójne (SHA-256 OK)" : "❌ Błąd sum kontrolnych"}: <code>${esc(r.filename)}</code></strong> (${r.size_mib} MiB)
              <div class="mt-4">Zweryfikowano plików: <strong>${r.verified_files}/${man.total_payload_files ?? 0}</strong> • Komponenty: ${(man.components || []).map(esc).join(", ")} • Sekrety: ${man.includes_secrets ? "TAK" : "NIE"}</div>
              ${(r.checksum_errors || []).length ? `<div class="mt-4">${r.checksum_errors.map(esc).join("<br/>")}</div>` : ""}
            </div>`;
          }
        } catch (err) {
          if (panel) panel.innerHTML = `<div class="alert alert-err">❌ ${esc(err.message)}</div>`;
        }
        return;
      }

      const bkRestOpen = t.closest("[data-bk-restore-open]");
      if (bkRestOpen) {
        _openArchiveRestoreDrawer(bkRestOpen.dataset.bkRestoreOpen);
        return;
      }

      if (t.id === "btn-bk-restore-close") {
        const panel = $("#bk-restore-panel");
        if (panel) panel.innerHTML = "";
        return;
      }

      if (t.id === "btn-bk-restore-preview" || t.id === "btn-bk-restore-apply") {
        const wrap = $("#bk-restore-panel")?.querySelector("[data-restore-file]");
        const fn = wrap?.dataset?.restoreFile;
        const out = $("#bk-restore-result");
        if (!fn || !out) return;
        const comps = Array.from(wrap.querySelectorAll("input.bk-restore-cb:checked")).map((x) => x.value);
        if (!comps.length) {
          showToast("Zaznacz przynajmniej jeden komponent do przywrócenia", true);
          return;
        }
        const mode = $("#bk-restore-mode")?.value || "merge";
        const include_secrets = !!$("#bk-restore-secrets")?.checked;
        const restore_bridge_state = !!$("#bk-restore-bridges")?.checked;
        const isConfirm = t.id === "btn-bk-restore-apply";
        if (isConfirm && !window.confirm(`Przywrócić komponenty (${comps.join(", ")}) z ${fn} w trybie "${mode}"?`)) {
          return;
        }
        out.innerHTML = `<div class="alert alert-info">⏳ ${isConfirm ? "Przywracanie wybranych komponentów…" : "Weryfikacja SHA-256 i podgląd (dry-run)…"}</div>`;
        try {
          const r = await apiJson("/api/backup/archive/restore", {
            method: "POST",
            body: JSON.stringify({
              filename: fn,
              components: comps,
              mode,
              include_secrets,
              restore_bridge_state,
              confirm: isConfirm,
            }),
          });
          if (r.dry_run) {
            const lines = (r.plan || []).map((p) => `• <strong>${esc(p.label)}</strong> (pliki: ${p.files}, tabele: ${(p.tables || []).length}${p.will_restore_secrets ? ", 🔐 +sekrety .env" : ""})`).join("<br/>");
            out.innerHTML = `<div class="alert alert-ok"><strong>🔎 Podgląd (dry-run) OK — SHA-256 zweryfikowane (${r.verified_files} plików):</strong><div class="mt-4">${lines}</div></div>`;
          } else {
            const rest = (r.restart_recommended || []).length ? `<div class="mt-4">Zalecany restart usług: <code>${esc(r.restart_recommended.join(", "))}</code></div>` : "";
            out.innerHTML = `<div class="alert alert-ok">✅ Przywrócono (${esc(r.mode)}): <strong>${esc((r.components || []).join(", "))}</strong>.${rest}</div>`;
            showToast(`Przywrócono backup: ${fn}`);
            ext.loadBackupStatus();
          }
        } catch (err) {
          out.innerHTML = `<div class="alert alert-err">❌ Błąd przywracania: ${esc(err.message)}</div>`;
        }
        return;
      }

      const bkDelBtn = t.closest("[data-bk-delete]");
      if (bkDelBtn) {
        const fn = bkDelBtn.dataset.bkDelete;
        if (!window.confirm(`Trwale usunąć archiwum backupu "${fn}" z hosta?`)) return;
        try {
          await apiJson("/api/backup/archive/delete", {
            method: "POST",
            body: JSON.stringify({ filenames: [fn] }),
          });
          showToast(`Usunięto archiwum: ${fn}`);
          ext.loadBackupStatus();
        } catch (err) {
          showToast(err.message, true);
        }
        return;
      }

      if (t.id === "btn-backup-import-confirm" && pendingBackupSnapshot) {
        try {
          const r = await apiJson("/api/backup/import", {
            method: "POST",
            body: JSON.stringify({ snapshot: pendingBackupSnapshot, confirm: true }),
          });
          pendingBackupSnapshot = null;
          $("#backup-import-preview").innerHTML = `<div class="alert alert-ok">✅ Przywrócono snapshot: osoby=${r.persons_applied}, zakresy=${r.overrides_applied}, klucze .env=${(r.config_applied || []).length}.</div>`;
          showToast("Przywrócono snapshot konfiguracji");
          ext.loadBackupStatus();
        } catch (err) {
          showToast(err.message, true);
        }
        return;
      }
      if (t.id === "btn-backup-import-cancel") {
        pendingBackupSnapshot = null;
        $("#backup-import-preview").innerHTML = "";
      }
    });
  });

  ext.getMatchSuggestionsCache = () => matchSuggestionsCache;
  window.AlfredExt = ext;
})();
