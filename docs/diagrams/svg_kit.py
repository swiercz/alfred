"""Reusable SVG diagram and UML Sequence Diagram engine for Alfred documentation.

Produces standalone, crisp, zero-dependency SVG 1.1 files with:
- Clean typography, subtle shadows, rounded cards, trust-zone containers
- Exact lifeline-safe UML sequence diagrams (top/bottom participants, alt/opt/par/loop frames,
  numbered call/return arrows, self-calls, callout notes, privacy badges)
- Built-in XML well-formedness & bounding-box / text-overflow validation
"""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from html import escape
from pathlib import Path
from typing import Sequence

FONT_SANS = "Inter, 'Segoe UI', system-ui, -apple-system, Roboto, Arial, sans-serif"
FONT_MONO = "'JetBrains Mono', 'Fira Code', Consolas, ui-monospace, monospace"

# Semantic color themes: (header_fill, body_fill, border_stroke, header_text, body_text)
THEMES: dict[str, tuple[str, str, str, str, str]] = {
    "home": ("#1E3A5F", "#EFF6FF", "#93C5FD", "#FFFFFF", "#0F172A"),
    "vpn": ("#0F766E", "#F0FDFA", "#5EEAD4", "#FFFFFF", "#134E4A"),
    "numa0": ("#312E81", "#EEF2FF", "#A5B4FC", "#FFFFFF", "#1E1B4B"),
    "numa1": ("#065F46", "#ECFDF5", "#6EE7B7", "#FFFFFF", "#064E3B"),
    "storage": ("#92400E", "#FFFBEB", "#FCD34D", "#FFFFFF", "#451A03"),
    "galileo": ("#334155", "#F1F5F9", "#94A3B8", "#FFFFFF", "#0F172A"),
    "security": ("#BE123C", "#FFF1F2", "#FDA4AF", "#FFFFFF", "#881337"),
    "cloud": ("#5B21B6", "#F5F3FF", "#C4B5FD", "#FFFFFF", "#2E1065"),
    "hps": ("#0369A1", "#F0F9FF", "#7DD3FC", "#FFFFFF", "#0C4A6E"),
    "neutral": ("#475569", "#FFFFFF", "#CBD5E1", "#FFFFFF", "#0F172A"),
}


def est_text_px(text: str, font_size: float, bold: bool = False, mono: bool = False) -> float:
    """Conservative width estimate in px for Latin/Polish sans-serif or monospace glyphs."""
    factor = 0.62 if mono else (0.58 if bold else 0.54)
    wide = sum(1 for ch in text if ch in "MWmwĄĘŁÓŚŻŹ@#%&")
    narrow = sum(1 for ch in text if ch in "ilI1.,:;|!()[]' ")
    normal = len(text) - wide - narrow
    return (normal * factor + wide * (factor + 0.14) + narrow * (factor * 0.55)) * font_size


def wrap_text(text: str, max_px: float, font_size: float, bold: bool = False) -> list[str]:
    """Word-wrap `text` so no line exceeds `max_px` (honoring explicit newlines)."""
    out: list[str] = []
    for raw_para in text.split("\n"):
        words = raw_para.split()
        if not words:
            out.append("")
            continue
        cur = words[0]
        for w in words[1:]:
            cand = f"{cur} {w}"
            if est_text_px(cand, font_size, bold=bold) <= max_px:
                cur = cand
            else:
                out.append(cur)
                cur = w
        out.append(cur)
    return out


class SvgCanvas:
    """Lightweight structured SVG 1.1 builder with automatic defs and strict validation."""

    def __init__(self, width: int, height: int, *, title: str = "", bg: str = "#F8FAFC") -> None:
        self.width = width
        self.height = height
        self.title = title
        self.bg = bg
        self._layers: dict[str, list[str]] = {
            "bg": [],
            "zones": [],
            "cards": [],
            "arrows": [],
            "labels": [],
            "overlay": [],
        }
        self._warnings: list[str] = []
        self._card_boxes: list[tuple[str, float, float, float, float]] = []
        self._arrow_segments: list[tuple[str, tuple[float, float], tuple[float, float]]] = []

    def add(self, elem: str, layer: str = "cards") -> None:
        self._layers[layer].append(elem)

    def rect(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        *,
        fill: str = "#FFFFFF",
        stroke: str = "#CBD5E1",
        stroke_width: float = 1.5,
        rx: float = 8,
        dash: str | None = None,
        shadow: bool = False,
        opacity: float | None = None,
        layer: str = "cards",
    ) -> None:
        attrs = [
            f'x="{x:.1f}"',
            f'y="{y:.1f}"',
            f'width="{w:.1f}"',
            f'height="{h:.1f}"',
            f'rx="{rx:.1f}"',
            f'fill="{fill}"',
            f'stroke="{stroke}"',
            f'stroke-width="{stroke_width}"',
        ]
        if dash:
            attrs.append(f'stroke-dasharray="{dash}"')
        if shadow:
            attrs.append('filter="url(#shadow)"')
        if opacity is not None:
            attrs.append(f'fill-opacity="{opacity}"')
        self.add(f"<rect {' '.join(attrs)}/>", layer)

    def text(
        self,
        x: float,
        y: float,
        content: str,
        *,
        size: float = 12,
        fill: str = "#0F172A",
        weight: str = "400",
        anchor: str = "start",
        mono: bool = False,
        layer: str = "labels",
        max_width: float | None = None,
    ) -> None:
        if max_width is not None:
            est = est_text_px(content, size, bold=(weight in ("600", "700", "bold")), mono=mono)
            if est > max_width + 6:
                self._warnings.append(f"Text overflow ({est:.0f}px > {max_width:.0f}px): {content!r}")
        fam = FONT_MONO if mono else FONT_SANS
        self.add(
            f'<text x="{x:.1f}" y="{y:.1f}" font-family="{fam}" font-size="{size}" '
            f'font-weight="{weight}" fill="{fill}" text-anchor="{anchor}">{escape(content)}</text>',
            layer,
        )

    def badge(
        self,
        x: float,
        y: float,
        label: str,
        *,
        fill: str = "#E2E8F0",
        text_fill: str = "#1E293B",
        stroke: str | None = None,
        size: float = 10,
        pad_x: float = 7,
        h: float = 19,
        align_right: bool = False,
        layer: str = "overlay",
    ) -> float:
        w = max(36.0, est_text_px(label, size, bold=True) + pad_x * 2)
        bx = x - w if align_right else x
        st = stroke or fill
        self.rect(bx, y, w, h, fill=fill, stroke=st, stroke_width=1.0, rx=h / 2, layer=layer)
        self.text(bx + w / 2, y + h / 2 + size * 0.35, label, size=size, fill=text_fill, weight="700", anchor="middle", layer=layer)
        return w

    def zone_box(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        title: str,
        subtitle: str = "",
        *,
        theme: str = "home",
        dash: str | None = None,
        badge_text: str | None = None,
        layer: str = "zones",
    ) -> None:
        hdr_bg, body_bg, border, hdr_fg, _ = THEMES[theme]
        self.rect(x, y, w, h, fill=body_bg, stroke=border, stroke_width=2.0, rx=12, dash=dash, shadow=True, layer=layer)
        # Header band with rounded top corners
        hh = 34 if not subtitle else 46
        self.add(
            f'<path d="M {x+12:.1f} {y:.1f} H {x+w-12:.1f} Q {x+w:.1f} {y:.1f} {x+w:.1f} {y+12:.1f} '
            f'V {y+hh:.1f} H {x:.1f} V {y+12:.1f} Q {x:.1f} {y:.1f} {x+12:.1f} {y:.1f} Z" fill="{hdr_bg}"/>',
            layer,
        )
        self.text(x + 14, y + 21, title, size=13.5, fill=hdr_fg, weight="700", layer=layer, max_width=w - 28)
        if subtitle:
            self.text(x + 14, y + 38, subtitle, size=10.5, fill=hdr_fg, weight="400", layer=layer, max_width=w - 28)
        if badge_text:
            self.badge(
                x + w - 10,
                y + 8,
                badge_text,
                fill="#FFFFFF",
                text_fill=hdr_bg,
                size=9.5,
                align_right=True,
                layer=layer,
            )

    def card(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        title: str,
        lines: Sequence[str],
        *,
        accent: str = "#1E3A5F",
        fill: str = "#FFFFFF",
        stroke: str = "#CBD5E1",
        badge_text: str | None = None,
        badge_fill: str | None = None,
        badge_fg: str = "#FFFFFF",
        title_size: float = 12.0,
        body_size: float = 10.2,
        layer: str = "cards",
    ) -> None:
        self._card_boxes.append((title, x, y, x + w, y + h))
        self.rect(x, y, w, h, fill=fill, stroke=stroke, stroke_width=1.4, rx=8, shadow=True, layer=layer)
        self.rect(x + 1, y + 1, 5, h - 2, fill=accent, stroke=accent, stroke_width=0, rx=2, layer=layer)
        badge_w = 0.0
        if badge_text:
            badge_w = self.badge(
                x + w - 8,
                y + 7,
                badge_text,
                fill=badge_fill or accent,
                text_fill=badge_fg,
                size=9.0,
                h=17,
                align_right=True,
                layer=layer,
            )
        self.text(
            x + 14,
            y + 20,
            title,
            size=title_size,
            fill="#0F172A",
            weight="700",
            layer=layer,
            max_width=w - 24 - badge_w,
        )
        cy = y + 36
        avail_w = w - 22
        line_h = body_size * 1.38
        for raw_line in lines:
            wrapped = wrap_text(raw_line, avail_w, body_size)
            for wl in wrapped:
                if cy > y + h - 5:
                    self._warnings.append(f"Card height overflow in {title!r}: {wl!r}")
                self.text(x + 14, cy, wl, size=body_size, fill="#334155", layer=layer)
                cy += line_h

    def arrow(
        self,
        points: Sequence[tuple[float, float]],
        *,
        color: str = "#334155",
        width: float = 2.0,
        dash: str | None = None,
        marker_end: str = "arrow-slate",
        marker_start: str | None = None,
        label: str | None = None,
        label_pos: tuple[float, float] | None = None,
        label_size: float = 10.0,
        layer: str = "arrows",
    ) -> None:
        if layer == "arrows":
            tag = (label or f"{points[0]}->{points[-1]}").replace("\n", " ")
            for i in range(len(points) - 1):
                self._arrow_segments.append((tag, points[i], points[i + 1]))
        pts_str = " ".join(f"{px:.1f},{py:.1f}" for px, py in points)
        attrs = [
            f'points="{pts_str}"',
            'fill="none"',
            f'stroke="{color}"',
            f'stroke-width="{width}"',
            'stroke-linejoin="round"',
            'stroke-linecap="round"',
        ]
        if dash:
            attrs.append(f'stroke-dasharray="{dash}"')
        if marker_end:
            attrs.append(f'marker-end="url(#{marker_end})"')
        if marker_start:
            attrs.append(f'marker-start="url(#{marker_start})"')
        self.add(f"<polyline {' '.join(attrs)}/>", layer)
        if label:
            if label_pos is None:
                mid = len(points) // 2
                lx = (points[mid - 1][0] + points[mid][0]) / 2
                ly = (points[mid - 1][1] + points[mid][1]) / 2 - 6
            else:
                lx, ly = label_pos
            lines = label.split("\n")
            lw = max(est_text_px(l, label_size, bold=True) for l in lines) + 12
            lh = len(lines) * (label_size + 3) + 6
            self.rect(lx - lw / 2, ly - lh / 2, lw, lh, fill="#FFFFFF", stroke=color, stroke_width=1.0, rx=5, layer="labels")
            ty = ly - lh / 2 + label_size + 2
            for l in lines:
                self.text(lx, ty, l, size=label_size, fill=color, weight="600", anchor="middle", layer="labels")
                ty += label_size + 3

    def render(self) -> str:
        markers = [
            ("arrow-slate", "#334155"),
            ("arrow-blue", "#1D4ED8"),
            ("arrow-teal", "#0F766E"),
            ("arrow-emerald", "#047857"),
            ("arrow-indigo", "#4338CA"),
            ("arrow-purple", "#6D28D9"),
            ("arrow-red", "#BE123C"),
            ("arrow-amber", "#B45309"),
        ]
        marker_defs = []
        for mid, col in markers:
            marker_defs.append(
                f'<marker id="{mid}" viewBox="0 0 10 10" refX="8.5" refY="5" '
                f'markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
                f'<path d="M 0 1.2 L 9 5 L 0 8.8 z" fill="{col}"/></marker>'
            )
            marker_defs.append(
                f'<marker id="{mid}-open" viewBox="0 0 10 10" refX="8.5" refY="5" '
                f'markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
                f'<path d="M 1 1.5 L 8.5 5 L 1 8.5" fill="none" stroke="{col}" stroke-width="1.8" stroke-linecap="round"/></marker>'
            )
        defs = (
            "<defs>"
            '<filter id="shadow" x="-4%" y="-4%" width="108%" height="110%">'
            '<feDropShadow dx="0" dy="2" stdDeviation="2.5" flood-color="#0F172A" flood-opacity="0.08"/>'
            "</filter>"
            + "".join(marker_defs)
            + "</defs>"
        )
        parts = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {self.width} {self.height}" '
            f'width="{self.width}" height="{self.height}" role="img" aria-label="{escape(self.title)}">',
            f"<title>{escape(self.title)}</title>",
            defs,
            f'<rect x="0" y="0" width="{self.width}" height="{self.height}" fill="{self.bg}"/>',
        ]
        for layer in ("bg", "zones", "cards", "arrows", "labels", "overlay"):
            parts.extend(self._layers[layer])
        parts.append("</svg>")
        return "\n".join(parts)

    def _check_geometry(self) -> None:
        # 1. Card-card overlap check
        for i, (t1, x1, y1, x2, y2) in enumerate(self._card_boxes):
            for t2, ax1, ay1, ax2, ay2 in self._card_boxes[i + 1 :]:
                if x1 < ax2 - 1 and x2 > ax1 + 1 and y1 < ay2 - 1 and y2 > ay1 + 1:
                    self._warnings.append(f"Card overlap: {t1!r} overlaps {t2!r}")
        # 2. Orthogonal arrow segment cutting through interior of any card
        eps = 4.0
        for tag, (px1, py1), (px2, py2) in self._arrow_segments:
            sx1, sx2 = min(px1, px2), max(px1, px2)
            sy1, sy2 = min(py1, py2), max(py1, py2)
            for title, cx1, cy1, cx2, cy2 in self._card_boxes:
                # Strict interior box (inset by eps so arrows starting/ending at border don't trigger)
                ix1, iy1, ix2, iy2 = cx1 + eps, cy1 + eps, cx2 - eps, cy2 - eps
                if sx1 < ix2 and sx2 > ix1 and sy1 < iy2 and sy2 > iy1:
                    self._warnings.append(f"Arrow {tag!r} cuts through card {title!r}")

    def write(self, path: Path) -> list[str]:
        self._check_geometry()
        svg_str = self.render()
        # Validate strict XML well-formedness
        ET.fromstring(svg_str.encode("utf-8"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(svg_str, encoding="utf-8")
        return list(self._warnings)


# ---------------------------------------------------------------------------
# UML Sequence Diagram Builder
# ---------------------------------------------------------------------------

@dataclass
class Participant:
    pid: str
    title: str
    subtitle: str = ""
    theme: str = "neutral"


@dataclass
class _SeqItem:
    kind: str
    data: dict


class SequenceDiagram:
    """Automatic-layout UML sequence diagram generator with alt/opt/par frames and notes."""

    def __init__(
        self,
        title: str,
        subtitle: str,
        participants: Sequence[Participant],
        *,
        col_width: float = 215.0,
        margin_x: float = 48.0,
        badge: str = "Alfred v2.104",
    ) -> None:
        self.title = title
        self.subtitle = subtitle
        self.participants = list(participants)
        self.col_width = col_width
        self.margin_x = margin_x
        self.badge = badge
        self._items: list[_SeqItem] = []
        self._step_num = 0

    def msg(
        self,
        src: str,
        dst: str,
        label: str,
        *,
        style: str = "sync",  # sync | async | return | block | cloud | local
        number: bool = True,
        sublabel: str = "",
    ) -> None:
        if number:
            self._step_num += 1
            prefix = f"{self._step_num}. "
        else:
            prefix = ""
        self._items.append(
            _SeqItem(
                "msg",
                {"src": src, "dst": dst, "label": prefix + label, "sublabel": sublabel, "style": style},
            )
        )

    def note(self, pid_from: str, pid_to: str, text: str, *, theme: str = "storage") -> None:
        self._items.append(_SeqItem("note", {"from": pid_from, "to": pid_to, "text": text, "theme": theme}))

    def divider(self, text: str) -> None:
        self._items.append(_SeqItem("divider", {"text": text}))

    def frame_start(self, kind: str, guard: str, *, theme: str = "numa0") -> None:
        self._items.append(_SeqItem("frame_start", {"kind": kind, "guard": guard, "theme": theme}))

    def frame_else(self, guard: str) -> None:
        self._items.append(_SeqItem("frame_else", {"guard": guard}))

    def frame_end(self) -> None:
        self._items.append(_SeqItem("frame_end", {}))

    def _style_spec(self, style: str) -> tuple[str, str | None, str]:
        # (color, dash, marker_end)
        return {
            "sync": ("#1E3A5F", None, "arrow-blue"),
            "async": ("#0F766E", "6,4", "arrow-teal-open"),
            "return": ("#475569", "5,4", "arrow-slate-open"),
            "block": ("#BE123C", "6,3", "arrow-red"),
            "cloud": ("#6D28D9", None, "arrow-purple"),
            "local": ("#047857", None, "arrow-emerald"),
        }.get(style, ("#334155", None, "arrow-slate"))

    def write(self, path: Path) -> list[str]:
        n = len(self.participants)
        p_idx = {p.pid: i for i, p in enumerate(self.participants)}
        box_w = self.col_width - 22
        has_multiline_title = any("\n" in p.title for p in self.participants)
        hdr_band_h = 38.0 if has_multiline_title else 27.0
        box_h = 64.0 if has_multiline_title else 54.0
        header_h = 78.0
        top_box_y = header_h + 18.0
        start_y = top_box_y + box_h + 26.0

        width = int(self.margin_x * 2 + n * self.col_width)
        cx = {p.pid: self.margin_x + i * self.col_width + self.col_width / 2 for i, p in enumerate(self.participants)}

        # Pass 1: calculate exact Y positions for every item & frame bounds
        y = start_y
        frame_stack: list[dict] = []
        closed_frames: list[dict] = []
        placements: list[tuple[float, _SeqItem, dict]] = []

        for item in self._items:
            if item.kind == "frame_start":
                y += 8
                fobj = {
                    "kind": item.data["kind"],
                    "guard": item.data["guard"],
                    "theme": item.data["theme"],
                    "y0": y,
                    "depth": len(frame_stack),
                    "elses": [],
                }
                frame_stack.append(fobj)
                y += 34
            elif item.kind == "frame_else":
                y += 8
                frame_stack[-1]["elses"].append((y, item.data["guard"]))
                y += 28
            elif item.kind == "frame_end":
                y += 10
                fobj = frame_stack.pop()
                fobj["y1"] = y
                closed_frames.append(fobj)
                y += 14
            elif item.kind == "divider":
                y += 10
                placements.append((y, item, {}))
                y += 34
            elif item.kind == "note":
                i1, i2 = p_idx[item.data["from"]], p_idx[item.data["to"]]
                x1 = min(cx[item.data["from"]], cx[item.data["to"]]) - box_w * 0.44
                x2 = max(cx[item.data["from"]], cx[item.data["to"]]) + box_w * 0.44
                nw = max(210.0, x2 - x1)
                lines = wrap_text(item.data["text"], nw - 24, 10.5)
                nh = max(32.0, len(lines) * 15.5 + 16)
                placements.append((y, item, {"x": x1, "w": nw, "h": nh, "lines": lines}))
                y += nh + 14
            elif item.kind == "msg":
                src, dst = item.data["src"], item.data["dst"]
                if src == dst:
                    lines = wrap_text(item.data["label"], 260, 10.8, bold=True)
                    sub = wrap_text(item.data["sublabel"], 260, 9.6) if item.data["sublabel"] else []
                    mh = max(44.0, (len(lines) + len(sub)) * 14.5 + 22)
                    placements.append((y, item, {"lines": lines, "sub": sub, "h": mh}))
                    y += mh + 12
                else:
                    span = abs(cx[dst] - cx[src])
                    max_lw = max(170.0, span - 32)
                    lines = wrap_text(item.data["label"], max_lw, 10.8, bold=True)
                    sub = wrap_text(item.data["sublabel"], max_lw, 9.6) if item.data["sublabel"] else []
                    mh = max(38.0, (len(lines) + len(sub)) * 14.0 + 20)
                    placements.append((y, item, {"lines": lines, "sub": sub, "h": mh}))
                    y += mh + 12

        bot_box_y = y + 16.0
        height = int(bot_box_y + box_h + 36.0)
        canvas = SvgCanvas(width, height, title=self.title)

        # Title header banner
        canvas.rect(0, 0, width, header_h, fill="#0F172A", stroke="#0F172A", stroke_width=0, rx=0, layer="bg")
        canvas.text(28, 32, self.title, size=18, fill="#FFFFFF", weight="700", layer="labels", max_width=width - 180)
        canvas.text(28, 56, self.subtitle, size=11.5, fill="#CBD5E1", weight="400", layer="labels", max_width=width - 180)
        canvas.badge(width - 24, 24, self.badge, fill="#1E293B", text_fill="#38BDF8", stroke="#38BDF8", size=10.5, h=24, align_right=True)

        # Lifelines
        for p in self.participants:
            px = cx[p.pid]
            canvas.add(
                f'<line x1="{px:.1f}" y1="{top_box_y + box_h:.1f}" x2="{px:.1f}" y2="{bot_box_y:.1f}" '
                f'stroke="#94A3B8" stroke-width="1.6" stroke-dasharray="6,5"/>',
                "bg",
            )

        # Participant top & bottom boxes (supports 1-line and 2-line titles cleanly)
        for box_y in (top_box_y, bot_box_y):
            for p in self.participants:
                hdr_bg, body_bg, border, hdr_fg, body_fg = THEMES[p.theme]
                bx = cx[p.pid] - box_w / 2
                canvas.rect(bx, box_y, box_w, box_h, fill=body_bg, stroke=border, stroke_width=1.8, rx=9, shadow=True, layer="cards")
                canvas.add(
                    f'<path d="M {bx+9:.1f} {box_y:.1f} H {bx+box_w-9:.1f} Q {bx+box_w:.1f} {box_y:.1f} '
                    f'{bx+box_w:.1f} {box_y+9:.1f} V {box_y+hdr_band_h:.1f} H {bx:.1f} V {box_y+9:.1f} '
                    f'Q {bx:.1f} {box_y:.1f} {bx+9:.1f} {box_y:.1f} Z" fill="{hdr_bg}"/>',
                    "cards",
                )
                tlines = [t.strip() for t in p.title.split("\n") if t.strip()]
                if len(tlines) == 1:
                    canvas.text(
                        cx[p.pid],
                        box_y + hdr_band_h / 2 + 4.5,
                        tlines[0],
                        size=11.3,
                        fill=hdr_fg,
                        weight="700",
                        anchor="middle",
                        layer="cards",
                        max_width=box_w - 10,
                    )
                else:
                    canvas.text(cx[p.pid], box_y + 15, tlines[0], size=10.8, fill=hdr_fg, weight="700", anchor="middle", layer="cards", max_width=box_w - 10)
                    canvas.text(cx[p.pid], box_y + 30, tlines[1], size=10.8, fill=hdr_fg, weight="700", anchor="middle", layer="cards", max_width=box_w - 10)
                if p.subtitle:
                    canvas.text(
                        cx[p.pid],
                        box_y + hdr_band_h + (box_h - hdr_band_h) / 2 + 4.0,
                        p.subtitle,
                        size=9.6,
                        fill=body_fg,
                        weight="500",
                        anchor="middle",
                        layer="cards",
                        max_width=box_w - 10,
                    )

        # UML Frames (drawn on zones layer so lifelines show gently and arrows sit cleanly on top)
        for fobj in closed_frames:
            pad = 22.0 + fobj["depth"] * 12.0
            fx = pad
            fw = width - pad * 2
            fy = fobj["y0"]
            fh = fobj["y1"] - fy
            hdr_bg, body_bg, border, hdr_fg, body_fg = THEMES[fobj["theme"]]
            canvas.rect(fx, fy, fw, fh, fill=body_bg, stroke=border, stroke_width=1.6, rx=8, opacity=0.42, layer="zones")
            # Classic UML pentagon tab
            tab_w = max(56.0, est_text_px(fobj["kind"], 10.5, bold=True) + 22)
            canvas.add(
                f'<polygon points="{fx:.1f},{fy:.1f} {fx+tab_w:.1f},{fy:.1f} {fx+tab_w:.1f},{fy+15:.1f} '
                f'{fx+tab_w-10:.1f},{fy+24:.1f} {fx:.1f},{fy+24:.1f}" fill="{hdr_bg}"/>',
                "zones",
            )
            canvas.text(fx + 10, fy + 16, fobj["kind"], size=10.5, fill=hdr_fg, weight="700", layer="zones")
            canvas.text(fx + tab_w + 10, fy + 16, f"[{fobj['guard']}]", size=10.8, fill=body_fg, weight="700", layer="zones")
            for ey, eguard in fobj["elses"]:
                canvas.add(
                    f'<line x1="{fx:.1f}" y1="{ey:.1f}" x2="{fx+fw:.1f}" y2="{ey:.1f}" '
                    f'stroke="{border}" stroke-width="1.4" stroke-dasharray="6,4"/>',
                    "zones",
                )
                canvas.text(fx + 14, ey + 17, f"[{eguard}]", size=10.5, fill=body_fg, weight="700", layer="zones")

        # Draw dividers, notes, and messages
        for py, item, meta in placements:
            if item.kind == "divider":
                ly = py + 12
                canvas.add(
                    f'<line x1="28" y1="{ly:.1f}" x2="{width-28}" y2="{ly:.1f}" stroke="#CBD5E1" stroke-width="1.5"/>',
                    "arrows",
                )
                tw = est_text_px(item.data["text"], 11.0, bold=True) + 26
                canvas.rect(width / 2 - tw / 2, ly - 12, tw, 24, fill="#E2E8F0", stroke="#94A3B8", stroke_width=1.0, rx=12, layer="labels")
                canvas.text(width / 2, ly + 4, item.data["text"], size=11.0, fill="#1E293B", weight="700", anchor="middle", layer="labels")
            elif item.kind == "note":
                hdr_bg, body_bg, border, _, body_fg = THEMES[item.data["theme"]]
                nx, nw, nh = meta["x"], meta["w"], meta["h"]
                canvas.rect(nx, py, nw, nh, fill=body_bg, stroke=border, stroke_width=1.4, rx=6, shadow=True, layer="labels")
                canvas.rect(nx + 1, py + 1, 4, nh - 2, fill=hdr_bg, stroke=hdr_bg, stroke_width=0, rx=2, layer="labels")
                ty = py + 17
                for line in meta["lines"]:
                    canvas.text(nx + 13, ty, line, size=10.5, fill=body_fg, weight="500", layer="labels")
                    ty += 15.5
            elif item.kind == "msg":
                src, dst = item.data["src"], item.data["dst"]
                color, dash, marker = self._style_spec(item.data["style"])
                lines: list[str] = meta["lines"]
                sub: list[str] = meta["sub"]
                mh: float = meta["h"]
                if src == dst:
                    x0 = cx[src]
                    loop_w = 42.0
                    y_top = py + 10
                    y_bot = py + mh - 8
                    canvas.arrow(
                        [(x0, y_top), (x0 + loop_w, y_top), (x0 + loop_w, y_bot), (x0 + 2, y_bot)],
                        color=color,
                        width=1.9,
                        dash=dash,
                        marker_end=marker,
                        layer="arrows",
                    )
                    # Label pill to the right of self-loop (or left if last column)
                    all_l = [(l, True) for l in lines] + [(s, False) for s in sub]
                    lw = max(est_text_px(t, 10.8 if b else 9.6, bold=b) for t, b in all_l) + 16
                    lh = len(all_l) * 14.5 + 8
                    if x0 + loop_w + lw + 16 < width - 12:
                        lx = x0 + loop_w + 8
                    else:
                        lx = x0 - lw - 12
                    ly = (y_top + y_bot) / 2 - lh / 2
                    canvas.rect(lx, ly, lw, lh, fill="#FFFFFF", stroke=color, stroke_width=1.0, rx=5, layer="labels")
                    ty = ly + 14
                    for t, b in all_l:
                        canvas.text(lx + 8, ty, t, size=10.8 if b else 9.6, fill=color if b else "#475569", weight="600" if b else "400", layer="labels")
                        ty += 14.5
                else:
                    x1, x2 = cx[src], cx[dst]
                    arrow_y = py + mh - 6
                    x2_adj = x2 - 2 if x2 > x1 else x2 + 2
                    canvas.arrow([(x1, arrow_y), (x2_adj, arrow_y)], color=color, width=2.0, dash=dash, marker_end=marker, layer="arrows")
                    all_l = [(l, True) for l in lines] + [(s, False) for s in sub]
                    lw = max(est_text_px(t, 10.8 if b else 9.6, bold=b) for t, b in all_l) + 16
                    lh = len(all_l) * 14.0 + 7
                    mid_x = (x1 + x2) / 2
                    lx = max(14.0, min(width - lw - 14.0, mid_x - lw / 2))
                    ly = arrow_y - lh - 5
                    canvas.rect(lx, ly, lw, lh, fill="#FFFFFF", stroke=color, stroke_width=1.0, rx=5, layer="labels")
                    ty = ly + 13.5
                    for t, b in all_l:
                        canvas.text(
                            lx + lw / 2,
                            ty,
                            t,
                            size=10.8 if b else 9.6,
                            fill=color if b else "#475569",
                            weight="600" if b else "400",
                            anchor="middle",
                            layer="labels",
                        )
                        ty += 14.0

        return canvas.write(path)
