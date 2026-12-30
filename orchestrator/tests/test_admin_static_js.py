"""Static syntax & scoping regression checks for Admin UI JavaScript bundles.

Catches syntax hazards that Python unit tests otherwise miss (such as duplicate
``const``/``let`` re-declarations in the same block scope, unbalanced delimiters,
or missing ``<script>`` static assets referenced from ``index.html``).
"""

from __future__ import annotations

import pathlib
import re
import unittest

STATIC_DIR = pathlib.Path(__file__).resolve().parent.parent / "admin_static"


def _strip_js_comments_and_strings(src: str) -> tuple[str, str]:
    """Replace JS comments, string/template/regex literals with whitespace while preserving newlines."""
    i, n = 0, len(src)
    out: list[str] = []
    state = "code"
    tpl_expr_depth: list[int] = []
    prev_sig = ""

    while i < n:
        c = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if state == "code":
            if c == "/" and nxt == "/":
                state = "line_comment"
                i += 2
                continue
            if c == "/" and nxt == "*":
                state = "block_comment"
                i += 2
                continue
            if c == '"':
                state = "dq"
                out.append(" ")
                prev_sig = '"'
                i += 1
                continue
            if c == "'":
                state = "sq"
                out.append(" ")
                prev_sig = "'"
                i += 1
                continue
            if c == "`":
                state = "tpl"
                out.append(" ")
                i += 1
                continue
            if c == "/" and prev_sig in (
                "",
                "(",
                "[",
                "{",
                ",",
                ";",
                ":",
                "=",
                "!",
                "&",
                "|",
                "?",
                "+",
                "-",
                "*",
                "%",
                "^",
                "~",
                "<",
                ">",
                "\n",
            ):
                j = i + 1
                in_cls = False
                ok = False
                while j < n and src[j] != "\n":
                    if src[j] == "\\":
                        j += 2
                        continue
                    if src[j] == "[":
                        in_cls = True
                    elif src[j] == "]":
                        in_cls = False
                    elif src[j] == "/" and not in_cls:
                        ok = True
                        break
                    j += 1
                if ok:
                    out.append(" ")
                    prev_sig = "/"
                    i = j + 1
                    while i < n and src[i].isalpha():
                        i += 1
                    continue

            if c == "}" and tpl_expr_depth and tpl_expr_depth[-1] == 0:
                tpl_expr_depth.pop()
                state = "tpl"
                out.append(" ")
                i += 1
                continue
            if tpl_expr_depth:
                if c == "{":
                    tpl_expr_depth[-1] += 1
                elif c == "}":
                    tpl_expr_depth[-1] -= 1

            out.append(c)
            if not c.isspace():
                prev_sig = c
            elif c == "\n":
                prev_sig = "\n"
            i += 1
        elif state == "line_comment":
            if c == "\n":
                out.append("\n")
                state = "code"
                prev_sig = "\n"
            i += 1
        elif state == "block_comment":
            if c == "*" and nxt == "/":
                state = "code"
                i += 2
            else:
                if c == "\n":
                    out.append("\n")
                i += 1
        elif state == "dq":
            if c == "\\":
                i += 2
            elif c == '"':
                state = "code"
                i += 1
            else:
                if c == "\n":
                    out.append("\n")
                i += 1
        elif state == "sq":
            if c == "\\":
                i += 2
            elif c == "'":
                state = "code"
                i += 1
            else:
                if c == "\n":
                    out.append("\n")
                i += 1
        elif state == "tpl":
            if c == "\\":
                i += 2
            elif c == "$" and nxt == "{":
                tpl_expr_depth.append(0)
                state = "code"
                out.append(" ")
                prev_sig = "{"
                i += 2
            elif c == "`":
                state = "code"
                prev_sig = "`"
                i += 1
            else:
                if c == "\n":
                    out.append("\n")
                i += 1

    return "".join(out), state


class TestAdminStaticJs(unittest.TestCase):
    def test_all_script_references_exist(self) -> None:
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        scripts = re.findall(r'<script\s+src="/static/([^"]+)"', html)
        self.assertIn("app.js", scripts)
        self.assertIn("extensions.js", scripts)
        self.assertIn("workspace.js", scripts)
        for name in scripts:
            self.assertTrue((STATIC_DIR / name).is_file(), f"Missing static script {name}")

    def test_js_balanced_delimiters_and_no_duplicate_block_declarations(self) -> None:
        js_files = sorted(STATIC_DIR.glob("*.js"))
        self.assertGreaterEqual(len(js_files), 3)

        delims = {"(": ")", "[": "]", "{": "}"}
        for path in js_files:
            with self.subTest(file=path.name):
                src = path.read_text(encoding="utf-8")
                clean, final_state = _strip_js_comments_and_strings(src)
                self.assertEqual(final_state, "code", f"{path.name} ended inside {final_state}")

                stack: list[tuple[str, int]] = []
                ln = 1
                for ch in clean:
                    if ch == "\n":
                        ln += 1
                    elif ch in delims:
                        stack.append((ch, ln))
                    elif ch in delims.values():
                        self.assertTrue(stack, f"{path.name}:{ln} unexpected closing {ch!r}")
                        opener, open_ln = stack.pop()
                        self.assertEqual(
                            delims[opener],
                            ch,
                            f"{path.name}:{ln} mismatched {ch!r} for {opener!r} opened at line {open_ln}",
                        )
                self.assertEqual(stack, [], f"{path.name} unclosed delimiters: {stack}")

                # Check duplicate const/let bindings in the same brace block (excluding loop headers)
                no_for = re.sub(r"\bfor\s*\([^)]*\)", "for ()", clean)
                scope_stack: list[dict[str, int]] = [{}]
                ln = 1
                dups: list[tuple[str, int, int]] = []
                for m in re.finditer(r"\n|\{|\}|(?<![.$\w])(?:const|let)\s+([A-Za-z_$][\w$]*)", no_for):
                    tok = m.group(0)
                    if tok == "\n":
                        ln += 1
                    elif tok == "{":
                        scope_stack.append({})
                    elif tok == "}":
                        if len(scope_stack) > 1:
                            scope_stack.pop()
                    else:
                        ident = m.group(1)
                        cur = scope_stack[-1]
                        if ident in cur:
                            dups.append((ident, cur[ident], ln))
                        else:
                            cur[ident] = ln
                self.assertEqual(
                    dups,
                    [],
                    f"{path.name} has duplicate block-scoped const/let declarations: {dups}",
                )

    def test_no_top_level_global_const_let_collisions_across_scripts(self) -> None:
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        scripts = re.findall(r'<script\s+src="/static/([^"]+)"', html)
        globals_seen: dict[str, tuple[str, int]] = {}
        for name in scripts:
            src = (STATIC_DIR / name).read_text(encoding="utf-8")
            clean, _ = _strip_js_comments_and_strings(src)
            depth = 0
            ln = 1
            for m in re.finditer(r"\n|\{|\}|(?<![.$\w])(?:const|let|class)\s+([A-Za-z_$][\w$]*)", clean):
                tok = m.group(0)
                if tok == "\n":
                    ln += 1
                elif tok == "{":
                    depth += 1
                elif tok == "}":
                    depth = max(0, depth - 1)
                elif depth == 0:
                    ident = m.group(1)
                    if ident in globals_seen:
                        prev_file, prev_ln = globals_seen[ident]
                        self.fail(
                            f"Global lexical collision for {ident!r}: {prev_file}:{prev_ln} vs {name}:{ln}"
                        )
                    globals_seen[ident] = (name, ln)

    def test_section_subtabs_match_dom_and_wired_in_core_app(self) -> None:
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        app_js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
        ext_js = (STATIC_DIR / "extensions.js").read_text(encoding="utf-8")

        # Core app.js must own [data-subtab-group] clicks (zero dependency on extensions.js)
        self.assertIn('[data-subtab-group] .subtab-btn[data-subtab]', app_js)
        self.assertNotIn('[data-subtab-group] .subtab-btn[data-subtab]', ext_js)

        # Parse SECTION_SUBTABS from app.js
        m_map = re.search(r"const SECTION_SUBTABS\s*=\s*\{(.*?)\};", app_js, re.S)
        self.assertIsNotNone(m_map, "SECTION_SUBTABS missing from app.js")
        js_subtabs: dict[str, list[str]] = {}
        for gm in re.finditer(r"(\w+)\s*:\s*\[([^\]]+)\]", m_map.group(1)):
            js_subtabs[gm.group(1)] = re.findall(r'"([^"]+)"', gm.group(2))

        groups = re.findall(r'data-subtab-group="([^"]+)"', html)
        self.assertGreaterEqual(len(groups), 6)
        self.assertIn("bridges", groups)

        from html.parser import HTMLParser

        class _DirectSubpanelFinder(HTMLParser):
            def __init__(self) -> None:
                super().__init__()
                self.stack: list[tuple[str, str]] = []
                self.direct_subpanels: dict[str, list[str]] = {}

            def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
                ad = dict(attrs)
                el_id = ad.get("id") or ""
                cls = set((ad.get("class") or "").split())
                if self.stack and self.stack[-1][0] == "section" and self.stack[-1][1].startswith("tab-"):
                    if "subpanel" in cls and el_id.startswith("subpanel-"):
                        tab_name = self.stack[-1][1][len("tab-") :]
                        self.direct_subpanels.setdefault(tab_name, []).append(el_id)
                if tag not in {"input", "img", "br", "hr", "meta", "link"}:
                    self.stack.append((tag, el_id))

            def handle_endtag(self, tag: str) -> None:
                for i in range(len(self.stack) - 1, -1, -1):
                    if self.stack[i][0] == tag:
                        del self.stack[i:]
                        break

        parser = _DirectSubpanelFinder()
        parser.feed(html)

        for grp in groups:
            with self.subTest(group=grp):
                self.assertIn(grp, js_subtabs, f"Missing SECTION_SUBTABS[{grp!r}] in app.js")
                sec_m = re.search(rf'<section id="tab-{grp}"[^>]*>(.*?)</section>', html, re.S)
                self.assertIsNotNone(sec_m, f"Missing <section id='tab-{grp}'>")
                bar_m = re.search(rf'data-subtab-group="{grp}"[^>]*>(.*?)</div>', sec_m.group(1), re.S)
                self.assertIsNotNone(bar_m)
                btn_subs = re.findall(r'data-subtab="([^"]+)"', bar_m.group(1))
                self.assertEqual(btn_subs, js_subtabs[grp])
                expected_panels = [f"subpanel-{grp}-{s}" for s in btn_subs]
                self.assertEqual(
                    parser.direct_subpanels.get(grp, []),
                    expected_panels,
                    f"Subpanels for tab-{grp} must be direct children of <section id='tab-{grp}'>",
                )

    def test_index_html_cache_busting_injection(self) -> None:
        from orchestrator.admin_server import _render_versioned_index_html, _static_asset_version

        ver = _static_asset_version()
        self.assertTrue(ver and ver != "0")
        raw = (STATIC_DIR / "index.html").read_bytes()
        rendered = _render_versioned_index_html(raw, asset_version="abc123").decode("utf-8")
        self.assertIn('data-asset-version="abc123"', rendered)
        for asset in ("style.css", "household_auth.js", "kg_graph.js", "app.js", "extensions.js", "workspace.js", "ledger.js", "list_kit.js"):
            self.assertIn(f'"/static/{asset}?v=abc123"', rendered)

    def test_performance_guards_no_runaway_loops_or_backdrop_blur(self) -> None:
        kg_src = (STATIC_DIR / "kg_graph.js").read_text(encoding="utf-8")
        css_src = (STATIC_DIR / "style.css").read_text(encoding="utf-8")
        lk_src = (STATIC_DIR / "list_kit.js").read_text(encoding="utf-8")
        app_src = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
        ext_src = (STATIC_DIR / "extensions.js").read_text(encoding="utf-8")

        # KG Explorer must use render-on-demand instead of unconditional 60fps loop
        self.assertIn("requestRender()", kg_src)
        self.assertIn("_isCanvasVisible()", kg_src)
        self.assertNotIn("_startLoop()", kg_src)

        # Sticky topbar & modals must not trigger heavy GPU backdrop-filter blur repaints
        self.assertNotIn("backdrop-filter", css_src)

        # ListKit must drain own MutationObserver records before resetting mutating flag
        self.assertIn("takeRecords()", lk_src)

        # Chat history & Debug Inspector must hydrate lazily instead of blocking initial load
        self.assertIn("ensureChatHistoryRendered", app_src)
        self.assertIn("renderDebugInspectorLazyShell", app_src)

        # Closed background jobs popover must skip innerHTML rebuilds during polling
        self.assertIn("!tray.open && !forceRender", ext_src)

    def test_tree_sidebar_unpacked_admin_lazy_loading_and_multifilter_contracts(self) -> None:
        app_src = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
        css_src = (STATIC_DIR / "style.css").read_text(encoding="utf-8")
        lk_src = (STATIC_DIR / "list_kit.js").read_text(encoding="utf-8")
        led_src = (STATIC_DIR / "ledger.js").read_text(encoding="utf-8")
        hh_src = (STATIC_DIR / "household_auth.js").read_text(encoding="utf-8")

        # 1. Collapsible tree sidebar + mobile compact selector
        self.assertIn("function initSidebarTreeNav()", app_src)
        self.assertIn("function syncSidebarTreeState(", app_src)
        self.assertIn("mobile-subtab-select", app_src)
        self.assertIn(".nav-tree-node", css_src)
        self.assertIn(".subtab-bar[data-subtab-group]", css_src)

        # 2. Administration unpacked into 10 dedicated single-purpose subpanels
        for sub in ("telemetry", "models", "mcp_router", "jobs", "agents", "config", "backup", "logs", "audit", "cleanup"):
            self.assertIn(f'"{sub}"', app_src)

        # 3. Universal progressive lazy loading + chunked/server IntersectionObserver rendering
        self.assertIn("function observeLoadMore(", lk_src)
        self.assertIn("uni-lazy-hidden", lk_src)
        self.assertIn("uni-lazy-footer", lk_src)
        self.assertIn("PROD_CLF_DICT_PAGE_SIZE", led_src)
        self.assertIn("EXP_SINGLE_CHUNK", led_src)
        self.assertIn("PANTRY_CHUNK", led_src)
        self.assertIn("hydrateBasketCategoryList", led_src)

        # 4. Multi-select + guaranteed "Wszyscy/Wszystkie" filter engine & household_auth fix
        self.assertIn("function enhanceMultiFilter(", lk_src)
        self.assertIn("function matchesMultiFilter(", lk_src)
        self.assertIn("function initAllMultiFilters(", lk_src)
        self.assertIn('keepValues: ["", "all"]', hh_src)

        # 5. Explicit "Szukaj" search-button commit model (changes wait for Search; quick pills stay instant)
        html_src = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        self.assertIn("function wireExplicitSearchBar(", lk_src)
        self.assertIn("uni-search-btn", lk_src)
        self.assertIn(".btn-search-dirty", css_src)
        for btn_id in (
            "btn-shop-filter-search",
            "btn-pantry-filter-search",
            "btn-shop-an-search",
            "btn-exp-ov-search",
            "btn-exp-basket-search",
            "btn-exp-single-search",
            "btn-rec-filter-search",
            "btn-er-filter-search",
            "btn-persons-search",
            "btn-contacts-search",
            "btn-bio-samples-search",
            "btn-sent-search",
            "btn-sent-threads-search",
            "btn-chat-scopes-search",
            "btn-ignored-search",
            "btn-bf-sel-search",
            "btn-cal-ev-search",
            "btn-router-ex-search",
            "btn-admin-jobs-hist-search",
            "btn-agent-prop-search",
        ):
            self.assertIn(f'id="{btn_id}"', html_src, f"Missing explicit Search button #{btn_id}")

        # 6. Universal clickable column sorting + chunked/server uni:sortchange wiring
        self.assertIn("function extractSortKey(", lk_src)
        self.assertIn("function attachTableSorting(", lk_src)
        self.assertIn("function initAllTableSorting(", lk_src)
        self.assertIn("th.uni-sortable-th", css_src)
        self.assertIn("uni:sortchange", led_src)
        self.assertIn("uni:sortchange", app_src)

        # 7. Visual loading feedback during filter / search / quick-pill / sort transitions
        self.assertIn("function setLoading(", lk_src)
        self.assertIn("function withLoading(", lk_src)
        self.assertIn(".uni-is-loading", css_src)
        self.assertIn(".btn-is-loading", css_src)
        self.assertIn(".chip-is-loading", css_src)

        # 8. Filtered aggregate stats bar, stacked trend, Add/Scan AI, Bills & Vehicles subtabs
        self.assertIn('id="exp-single-filter-summary"', html_src)
        self.assertIn("function _renderSingleExpensesSummary(", led_src)
        self.assertIn(".exp-single-stats-bar", css_src)
        for dom_id in (
            "subpanel-expenses-add",
            "subpanel-expenses-vehicles",
            "tab-accounts",
            "subpanel-accounts-list",
            "subpanel-accounts-connect",
            "subpanel-accounts-import",
            "exp-add-mode-bar",
            "exp-receipt-autocat",
            "exp-receipt-target-section",
            "exp-filter-section",
            "exp-filter-doc-type",
            "expenses-bills-history-tbody",
            "vehicles-garage-grid",
            "expenses-vehicles-tbody",
            "btn-veh-filter-search",
            "vehicle-edit-modal",
        ):
            self.assertIn(f'id="{dom_id}"', html_src, f"Missing new expenses element #{dom_id}")
        self.assertIn('data-tab="accounts"', html_src)
        self.assertIn('data-goto-tab="accounts/list"', html_src)
        self.assertNotIn('id="subpanel-expenses-ereceipts"', html_src)
        self.assertIn('if (t === "expenses" && s === "ereceipts") return ["accounts", "list"];', app_src)
        self.assertIn("exp-trend-legend", led_src)
        self.assertIn("bills_pln", led_src)
        self.assertIn("purchases_pln", led_src)
        self.assertIn("loadVehiclesPanel", led_src)
        self.assertIn("expenses-vehicles-tbody", lk_src)
        self.assertIn("expenses-bills-history-tbody", lk_src)

    def test_locale_aware_date_picker_and_formatting_contracts(self) -> None:
        html_src = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        app_src = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
        lk_src = (STATIC_DIR / "list_kit.js").read_text(encoding="utf-8")
        led_src = (STATIC_DIR / "ledger.js").read_text(encoding="utf-8")
        css_src = (STATIC_DIR / "style.css").read_text(encoding="utf-8")

        self.assertIn('<html lang="pl-PL">', html_src)
        for fn in ("function getAppLocale()", "function fmtDateOnly(", "function fmtMonthOnly(", "window.fmtDateOnly = fmtDateOnly"):
            self.assertIn(fn, app_src)

        for sym in (
            "LOCALE_DATE_SELECTOR",
            "function formatIsoToLocale(",
            "function parseLocaleToIso(",
            "function enhanceLocaleDateInput(",
            "function initLocaleDateInputs(",
            "uni-locale-cal-pop",
            'Object.defineProperty(nativeEl, "value"',
            "initLocaleDateInputs();",
        ):
            self.assertIn(sym, lk_src)

        for sel in (".uni-date-wrap", ".uni-date-display", ".uni-date-btn", ".uni-date-native", ".uni-cal-pop", ".uni-cal-grid", ".uni-cal-month-grid", ".uni-cal-time-row"):
            self.assertIn(sel, css_src)

        # No accidental American en-US toLocale* calls anywhere in static JS
        for path in sorted(STATIC_DIR.glob("*.js")):
            src = path.read_text(encoding="utf-8")
            self.assertIsNone(
                re.search(r'toLocale\w*\(\s*["\']en-US["\']', src),
                f"{path.name} must not format dates/numbers with en-US locale",
            )

        # Ledger tables and deadline pills must format dates via fmtDateOnly (not raw YYYY-MM-DD)
        self.assertIn("fmtDateOnly(ex.expense_date)", led_src)
        self.assertIn("fmtDateOnly(r.next_due_date)", led_src)
        self.assertIn("fmtDateOnly(dateIso)", led_src)
        self.assertIn("fmtDateOnly(p.last_purchased_at)", led_src)

    def test_sentiment_filter_dock_unified_scope_bar_and_removable_chips(self) -> None:
        html_src = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        app_src = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
        css_src = (STATIC_DIR / "style.css").read_text(encoding="utf-8")
        lk_src = (STATIC_DIR / "list_kit.js").read_text(encoding="utf-8")

        # Always-visible shared scope bar, unified period pills (no duplicate sent-date-presets), labeled fields
        for dom_id in (
            "sent-period-pills",
            "sent-custom-dates-wrap",
            "sent-scope-bar",
            "sent-scope-summary",
            "sent-active-filters",
            "sent-pending-pill",
            "btn-sent-reset-filters",
            "sent-narrative-scope-pill",
            "sent-speakers-filter-badge",
            "sent-chats-filter-badge",
        ):
            self.assertIn(f'id="{dom_id}"', html_src, f"Missing sentiment filter dock element #{dom_id}")
        self.assertNotIn('id="sent-date-presets"', html_src)
        self.assertNotIn('container: "sent-date-presets"', lk_src)

        # Shared #sent-scope-bar & #sent-active-filters must live inside #sentiment-filters-wrap (visible on Dashboard too)
        wrap_pos = html_src.index('id="sentiment-filters-wrap"')
        scope_pos = html_src.index('id="sent-scope-bar"')
        dash_pos = html_src.index('id="subpanel-sentiment-dashboard"')
        self.assertLess(wrap_pos, scope_pos)
        self.assertLess(scope_pos, dash_pos)

        # Human-readable Polish labels, 1-click chip clearing, row active highlights & synced multi-filters
        for sym in (
            "SENT_CAT_LABELS",
            "function syncSentimentPeriodUI()",
            "function clearSingleSentimentFilter(",
            "data-sent-clear-filter",
            "sent-row-active",
            'syncMultiFilter("#sent-speaker")',
            'syncMultiFilter("#sent-chat")',
        ):
            self.assertIn(sym, app_src)

        for sel in (".sent-filter-dock", ".sent-seg-group", ".sent-mode-switch", ".sent-scope-bar", ".sent-active-chip", "tr.sent-row-active"):
            self.assertIn(sel, css_src)

    def test_split_payer_widget_ui_and_wiring_contracts(self) -> None:
        html_src = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        led_src = (STATIC_DIR / "ledger.js").read_text(encoding="utf-8")
        hh_src = (STATIC_DIR / "household_auth.js").read_text(encoding="utf-8")
        css_src = (STATIC_DIR / "style.css").read_text(encoding="utf-8")

        for dom_id in (
            "exp-add-split-btn",
            "exp-add-payer-split-panel",
            "rec-add-split-btn",
            "rec-add-payer-split-panel",
            "exp-edit-split-btn",
            "exp-edit-payer-split-panel",
            "rec-edit-split-btn",
            "rec-edit-payer-split-panel",
            "rec-log-split-btn",
            "rec-log-payer-split-panel",
        ):
            self.assertIn(f'id="{dom_id}"', html_src, f"Missing split-payer UI element #{dom_id}")

        self.assertIn('<option value="split">', html_src)
        self.assertIn('keepValues: ["", "all", "split"]', hh_src)
        self.assertIn("refreshHouseholdPayers", hh_src)

        for sym in (
            "function createPayerSplitController(",
            "function initAllPayerSplitControllers(",
            "function payerBadgeHtml(",
            "function payerDetailText(",
            "function _expensePayerShares(",
            "payer_splits:",
            "refreshHouseholdPayers",
        ):
            self.assertIn(sym, led_src, f"Missing split-payer symbol {sym!r} in ledger.js")

        for sel in (
            ".payer-field-inline",
            ".payer-split-toggle-btn",
            ".payer-split-panel",
            ".payer-split-bar",
            ".payer-split-cards",
            ".pill-split-payer",
        ):
            self.assertIn(sel, css_src, f"Missing split-payer CSS selector {sel!r}")

    def test_expenses_trend_category_checkbox_filters(self) -> None:
        led_src = (STATIC_DIR / "ledger.js").read_text(encoding="utf-8")
        css_src = (STATIC_DIR / "style.css").read_text(encoding="utf-8")
        for sym in (
            "const expTrendSeriesFilter = { purchases: true, media: true, bills: true };",
            "function renderExpensesTrendChart(",
            'id="exp-trend-chk-purchases"',
            'id="exp-trend-chk-media"',
            'id="exp-trend-chk-bills"',
            'data-exp-trend-series="purchases"',
            'data-exp-trend-series="media"',
            'data-exp-trend-series="bills"',
            "trendBox.dataset.trendBound",
        ):
            self.assertIn(sym, led_src, f"Missing trend checkbox symbol {sym!r} in ledger.js")
        for sel in (".exp-trend-toggle", ".exp-trend-toggle-purchases", ".exp-trend-toggle-media", ".exp-trend-toggle-bills", ".exp-trend-visible-sum", ".exp-trend-empty"):
            self.assertIn(sel, css_src, f"Missing trend checkbox CSS selector {sel!r}")

    def test_recurring_rate_history_and_immutability_ui_contracts(self) -> None:
        html_src = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        led_src = (STATIC_DIR / "ledger.js").read_text(encoding="utf-8")
        css_src = (STATIC_DIR / "style.css").read_text(encoding="utf-8")
        for dom_id in (
            "rec-edit-immutable-note",
            "rec-edit-amount-change-box",
            "rec-edit-amount-eff-from",
            "rec-edit-amount-note",
            "rec-edit-history-details",
            "rec-edit-history-rows",
            "btn-rec-edit-history-add",
            "rec-log-update-rule-wrap",
            "rec-log-update-rule",
        ):
            self.assertIn(f'id="{dom_id}"', html_src, f"Missing recurring rate-history DOM element #{dom_id}")
        for sym in (
            "function _resolveRecAmountForDate(",
            "function renderRecEditHistoryRows(",
            "function syncRecEditAmountChangeUI(",
            "function syncRecLogUpdateRuleBox(",
            "amount_effective_from",
            "amount_history",
            "update_rule_amount",
            "amount_overrides",
            "rec-bf-amt-override",
        ):
            self.assertIn(sym, led_src, f"Missing recurring rate-history symbol {sym!r} in ledger.js")
        for sel in (".rec-immutable-note", ".rec-amount-change-box", ".rec-rate-history-box", ".rec-next-rate-pill", ".rec-bf-amt-override"):
            self.assertIn(sel, css_src, f"Missing recurring rate-history CSS selector {sel!r}")

    def test_mojtauron_ui_and_electricity_analytics_contracts(self) -> None:
        html_src = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        led_src = (STATIC_DIR / "ledger.js").read_text(encoding="utf-8")
        css_src = (STATIC_DIR / "style.css").read_text(encoding="utf-8")
        for dom_id in (
            "er-mode-tauron",
            "er-tauron-user",
            "er-tauron-pass",
            "er-tauron-linked-rec",
            "er-tauron-ppe",
            "er-tauron-client",
            "er-tauron-forecasts",
            "er-tauron-auto-prepaid",
            "er-myorlen-auto-prepaid",
            "btn-er-tauron-login",
            "er-tauron-mfa-box",
            "btn-er-tauron-mfa-confirm",
            "util-meter-group",
            "util-meter-select",
            "util-settlements-card",
            "util-settlements-list",
            "bills-history-role-pills",
        ):
            self.assertIn(f'id="{dom_id}"', html_src, f"Missing Mój TAURON UI element #{dom_id}")
        for sym in (
            "eparagon_tauron",
            "submitTauronLogin",
            "/api/expenses/ereceipts/tauron/login",
            "/api/expenses/utilities/book-forecast",
            "auto_book_prepaid_forecasts",
            "prepaid_in_advance",
            "data-book-pending-fc",
            "tauron_accounts",
            "unit_price_kwh",
            "yoy_unit_price_kwh_pct",
            "is_electricity_candidate",
            "renderUtilitiesSemiAnnualSettlements",
            "semi_annual_with_forecasts",
            "agreement_number",
            "billsHistoryRoleFilter",
        ):
            self.assertIn(sym, led_src, f"Missing Mój TAURON / electricity symbol {sym!r} in ledger.js")
        for sel in (
            ".util-bar-cur.metric-unit_price_kwh",
            ".util-settlements-grid",
            ".util-settle-card",
            ".rec-semi-badge",
            ".exp-amt-credit",
        ):
            self.assertIn(sel, css_src, f"Missing TAURON semi-annual CSS selector {sel!r}")

    def test_all_modals_and_jobs_tray_have_corner_x_and_outside_click_close(self) -> None:
        html_src = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        app_src = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
        ext_src = (STATIC_DIR / "extensions.js").read_text(encoding="utf-8")
        css_src = (STATIC_DIR / "style.css").read_text(encoding="utf-8")

        # 1. Background jobs modal has corner × in both static HTML & dynamic renderJobsTray, plus close handler
        self.assertIn('data-jobs-modal-close="1"', html_src)
        self.assertIn('data-jobs-modal-close="1"', ext_src)
        self.assertIn('[data-jobs-modal-close]', ext_src)
        self.assertIn(".jobs-pop-head-top", css_src)
        self.assertIn(".modal-close-x", css_src)

        # 2. Every .modal-backdrop / .drawer-backdrop in index.html must contain a .modal-close-x button
        modal_starts = [
            (m.group(1), m.start())
            for m in re.finditer(r'<div id="([^"]+)" class="(?:modal-backdrop|drawer-backdrop)[^"]*"', html_src)
        ]
        self.assertGreaterEqual(len(modal_starts), 20)
        for i, (mid, pos) in enumerate(modal_starts):
            end_pos = modal_starts[i + 1][1] if i + 1 < len(modal_starts) else len(html_src)
            block = html_src[pos:end_pos]
            self.assertIn(
                'class="modal-close-x',
                block,
                f"Modal/drawer #{mid} is missing a corner .modal-close-x button",
            )
            self.assertNotIn(
                "✖ Zamknij",
                block,
                f"Modal/drawer #{mid} still uses legacy '✖ Zamknij' text button instead of corner ×",
            )

        # 3. Unified outside-click & Escape dismissal covers #jobs-tray and all .modal-backdrop / .drawer-backdrop
        self.assertIn("#btn-cmd-palette-close", app_src)
        self.assertIn("function closeModalElement", app_src)
        self.assertIn("function getTopmostOpenModal", app_src)
        self.assertIn('target.matches?.(".modal-backdrop, .drawer-backdrop")', app_src)
        self.assertIn('const jobsTray = $("#jobs-tray")', app_src)
        self.assertIn("jobsTray.open = false", app_src)

    def test_utilities_energy_bracket_metric_disabling_tooltips_and_overview_3way_media_split(self) -> None:
        html_src = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        led_src = (STATIC_DIR / "ledger.js").read_text(encoding="utf-8")
        css_src = (STATIC_DIR / "style.css").read_text(encoding="utf-8")

        # 1. Enclosing "Energia" rectangle wrapping Gaz + Prąd in index.html & CSS
        self.assertIn('id="util-energy-frame"', html_src)
        self.assertIn('data-util-type="energy"', html_src)
        self.assertIn('data-util-metric="unit_price_kwh"', html_src)
        self.assertIn(".util-energy-frame.is-energy-active", css_src)
        self.assertIn(".sent-seg-btn.is-disabled", css_src)
        self.assertIn(".grid-5", css_src)
        self.assertIn(".exp-trend-toggle-media", css_src)
        self.assertIn(".util-tt-sub", css_src)

        # 2. Overview: Media tile between Razem and Zakupy + 3-way stacked bar checkboxes
        self.assertIn('class="grid-5 mt-12" id="exp-kpi-cards"', html_src)
        idx_razem = led_src.find("💰 Razem")
        idx_media = led_src.find('id="exp-kpi-media-card"', idx_razem)
        idx_purch = led_src.find("🛒 Zakupy i wydatki", idx_razem)
        self.assertTrue(0 < idx_razem < idx_media < idx_purch, "Media KPI tile must appear between Razem and Zakupy")
        for sym in (
            'id="exp-trend-chk-purchases"',
            'id="exp-trend-chk-media"',
            'id="exp-trend-chk-bills"',
            "UTIL_ALLOWED_METRICS",
            "_disabledMetricReason",
            "_syncUtilTypeAndMetricPills",
            "Składowe energii",
            "Podział wg mediów",
            "🔥 Gaz (m³)",
            "⚡ Prąd (kWh)",
            "💧 Woda (m³)",
            "⚡🔥 Energia (kWh)",
        ):
            self.assertIn(sym, led_src, f"Missing utilities/overview symbol {sym!r} in ledger.js")

    def test_utility_session_keepalive_ui_and_endpoint_contracts(self) -> None:
        html_src = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        led_src = (STATIC_DIR / "ledger.js").read_text(encoding="utf-8")
        srv_src = (STATIC_DIR.parent / "admin_server.py").read_text(encoding="utf-8")

        for dom_id in (
            "er-myorlen-keepalive",
            "er-myorlen-keepalive-min",
            "er-tauron-keepalive",
            "er-tauron-keepalive-min",
        ):
            self.assertIn(f'id="{dom_id}"', html_src, f"Missing keep-alive control #{dom_id}")

        for sym in (
            "data-er-keepalive",
            "/api/expenses/ereceipts/keepalive",
            "session_keepalive_enabled",
            "keepalive_interval_minutes",
            "last_keepalive_at",
            "keepalive_ok_streak",
            "session_expires_hint",
        ):
            self.assertIn(sym, led_src, f"Missing keep-alive symbol {sym!r} in ledger.js")

        self.assertIn('elif path == "/api/expenses/ereceipts/keepalive":', srv_src)
        self.assertIn("keepalive_ereceipt_account", srv_src)


if __name__ == "__main__":
    unittest.main()
