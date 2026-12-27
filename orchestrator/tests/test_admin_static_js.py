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


if __name__ == "__main__":
    unittest.main()
