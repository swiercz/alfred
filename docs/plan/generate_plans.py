"""Generates the apartment plans in docs/img: furniture, devices and sensors, dimensions, lighting,
heating, mmWave and audio proposals. Also writes docs/plan/interactive/layers.js.

Usage (from the repository root):  python docs/plan/generate_plans.py   (requires matplotlib)

Geometry read from the PDF floor plan (page pixels ~1300x920), scale ~1.72 cm/px
(calibration: bedroom+office = 20 m2, dimension 270 cm, the living room comes out at ~45 m2 vs 46.5 m2).

Dimensions, light points, floor heating loops and the bathroom layout live in docs/plan/layers.json - a single source
for the PNG images and the interactive plan (the script copies them to interactive/layers.js).
Devices have the same coordinates in the interactive plan (docs/plan/interactive/data.js) -
when moving devices, update both files.
"""
import json
import math

from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "img"
OUT.mkdir(parents=True, exist_ok=True)

import matplotlib

matplotlib.use("Agg")
import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
from matplotlib.legend_handler import HandlerBase
from matplotlib.lines import Line2D
from matplotlib.patches import Arc, Circle, Ellipse, FancyBboxPatch, Patch, Polygon, Rectangle, Wedge
from matplotlib.transforms import Affine2D

matplotlib.rcParams["hatch.linewidth"] = 0.6

# Dimensions, light points, floor heating loops and bathroom layout (shared with the interactive plan)
LAYERS = json.loads((Path(__file__).resolve().parent / "layers.json").read_text(encoding="utf-8"))


def compact_json(d):
    """JSON with one element of each top-level list and dict per line (readable git diffs)."""
    lines = []
    for i, (k, v) in enumerate(d.items()):
        sep = "," if i < len(d) - 1 else ""
        if isinstance(v, list):
            items = ["  " + json.dumps(e, ensure_ascii=False) for e in v]
            lines.append(f" {json.dumps(k)}: [\n" + ",\n".join(items) + f"\n ]{sep}")
        elif isinstance(v, dict):
            items = [f"  {json.dumps(kk, ensure_ascii=False)}: {json.dumps(vv, ensure_ascii=False)}" for kk, vv in v.items()]
            lines.append(f" {json.dumps(k)}: {{\n" + ",\n".join(items) + f"\n }}{sep}")
        else:
            lines.append(f" {json.dumps(k)}: {json.dumps(v, ensure_ascii=False)}{sep}")
    return "{\n" + "\n".join(lines) + "\n}"

S = 0.0172
X0, Y0 = 112, 643


def P(x, y):
    return ((x - X0) * S, (Y0 - y) * S)


def pts(lst):
    return [P(x, y) for (x, y) in lst]


WALL = "#3a3a3a"
FLOOR = "#f3e8d6"
FLOOR_BATH = "#e3ecf1"
FLOOR_STORE = "#e7e7e7"
FLOOR_BALC = "#eeeeee"
TXT = "#2f2f2f"
GLASS = "#45a9d8"
WOOD = "#d8b98e"
WOOD_EDGE = "#8a6a45"
WARD = "#eadbbf"
WARD_LINE = "#b99c70"
HALO = [pe.withStroke(linewidth=3, foreground="white")]

OUTER = [(67, 212), (500, 212), (500, 232), (675, 232), (675, 187), (950, 187), (1030, 688), (70, 688)]
# Room ids (dziecko, sypialnia, ...) are shared with layers.json and the interactive plan (data.js)
ROOMS = {
    "dziecko": [(112, 247), (362, 247), (362, 358), (392, 358), (392, 430), (112, 430)],
    "sypialnia": [(112, 437), (270, 437), (270, 643), (112, 643)],
    "biuro": [(270, 437), (365, 437), (447, 515), (447, 643), (270, 643)],
    "lazienka": [(712, 222), (915, 222), (925, 298), (812, 298), (812, 344), (712, 344)],
    "schowek": [(398, 245), (472, 245), (472, 280), (500, 280), (500, 320), (518, 320), (518, 352), (398, 352)],
    "salon": [(575, 262), (650, 262), (700, 265), (700, 350), (818, 350), (818, 318), (925, 318), (965, 563),
              (812, 563), (812, 645), (480, 645), (480, 505), (462, 490), (405, 432), (398, 420), (398, 358),
              (532, 358), (532, 265), (575, 265)],
    "balkon": [(848, 600), (985, 600), (998, 685), (848, 685)],
}
FLOOR_OF = {"lazienka": FLOOR_BATH, "schowek": FLOOR_STORE, "balkon": FLOOR_BALC}
LABELS = {
    "dziecko": ("Pokój Romka", "14,4 m²", (250, 372)),
    "sypialnia": ("Sypialnia", None, (190, 508)),
    "biuro": ("Biuro", "sypialnia + biuro: 20 m²", (352, 530)),
    "lazienka": ("Łazienka", "6,9 m²", (790, 262)),
    "schowek": ("Schowek", "3,1 m²", (437, 262)),
    "salon": ("Salon z aneksem", "46,5 m²", (690, 425)),
    "balkon": ("Balkon", "2,9 m²", (918, 640)),
}


def rect(ax, x1, y1, x2, y2, z=3, alpha=1.0, **kw):
    (a, b), (c, d) = P(x1, y2), P(x2, y1)
    r = Rectangle((a, b), c - a, d - b, zorder=z, alpha=alpha, **kw)
    ax.add_patch(r)
    return r


def rrect(ax, x1, y1, x2, y2, rad=0.05, z=3, alpha=1.0, **kw):
    (a, b), (c, d) = P(x1, y2), P(x2, y1)
    r = FancyBboxPatch((a, b), c - a, d - b, boxstyle=f"round,pad=0,rounding_size={rad}", zorder=z,
                       alpha=alpha, **kw)
    ax.add_patch(r)
    return r


def line(ax, a, b, z=4, alpha=1.0, **kw):
    (x1, y1), (x2, y2) = P(*a), P(*b)
    ax.plot([x1, x2], [y1, y2], zorder=z, alpha=alpha, solid_capstyle="butt", **kw)


def label(ax, xy, text, size=7, color="#5a5a5a", rot=0, z=6, weight="normal", style="normal"):
    x, y = P(*xy)
    ax.text(x, y, text, ha="center", va="center", fontsize=size, color=color, rotation=rot, zorder=z,
            fontweight=weight, fontstyle=style, path_effects=HALO)


def wardrobe(ax, x1, y1, x2, y2, alpha, text="szafa", show_label=True):
    rect(ax, x1, y1, x2, y2, facecolor=WARD, edgecolor=WOOD_EDGE, linewidth=0.9, alpha=alpha)
    line(ax, (x1, y1), (x2, y2), color=WARD_LINE, lw=0.7, alpha=alpha)
    line(ax, (x1, y2), (x2, y1), color=WARD_LINE, lw=0.7, alpha=alpha)
    tall = (y2 - y1) > 1.5 * (x2 - x1)
    if show_label:
        label(ax, ((x1 + x2) / 2, (y1 + y2) / 2), text, size=6.5, rot=90 if tall else 0)


def chair(ax, cx, cy, alpha, s=8):
    rrect(ax, cx - s, cy - s, cx + s, cy + s, rad=0.05, facecolor="#b39069", edgecolor="#7a5c3a", linewidth=0.7,
          alpha=alpha, z=3)


def window(ax, x1, y1, x2, y2, orient):
    rect(ax, x1, y1, x2, y2, facecolor="white", edgecolor="none", z=2.5)
    if orient == "v":
        for f in (0.35, 0.65):
            xx = x1 + (x2 - x1) * f
            line(ax, (xx, y1), (xx, y2), color=GLASS, lw=1.1, z=2.6)
        line(ax, (x1, y1), (x2, y1), color=WALL, lw=0.8, z=2.6)
        line(ax, (x1, y2), (x2, y2), color=WALL, lw=0.8, z=2.6)
    else:
        for f in (0.35, 0.65):
            yy = y1 + (y2 - y1) * f
            line(ax, (x1, yy), (x2, yy), color=GLASS, lw=1.1, z=2.6)
        line(ax, (x1, y1), (x1, y2), color=WALL, lw=0.8, z=2.6)
        line(ax, (x2, y1), (x2, y2), color=WALL, lw=0.8, z=2.6)


def door(ax, hinge, closed, angle, ccw=True, color="#5b5b5b"):
    hx, hy = P(*hinge)
    cx, cy = P(*closed)
    vx, vy = cx - hx, cy - hy
    rad = math.hypot(vx, vy)
    a0 = math.degrees(math.atan2(vy, vx))
    a1 = a0 + (angle if ccw else -angle)
    ex, ey = hx + rad * math.cos(math.radians(a1)), hy + rad * math.sin(math.radians(a1))
    ax.plot([hx, ex], [hy, ey], color=color, lw=1.6, zorder=5, solid_capstyle="round")
    t1, t2 = (a0, a1) if ccw else (a1, a0)
    ax.add_patch(Arc((hx, hy), 2 * rad, 2 * rad, theta1=t1, theta2=t2, color="#9a9a9a", lw=0.8, zorder=5))


def rotated(ax, patch, center_px, angle):
    cx, cy = P(*center_px)
    patch.set_transform(Affine2D().rotate_deg_around(cx, cy, angle) + ax.transData)
    ax.add_patch(patch)


def ac_unit(ax, text="klimatyzator", color="#5b7c99"):
    """AUX indoor unit: under the ceiling, in the middle of the wall below the camera, above the corner of the table."""
    rect(ax, 799, 582, 811, 626, facecolor="#eef4f9", edgecolor=color, linewidth=1.0, linestyle=(0, (3, 2)), z=4.5)
    (x1, y1), (x2, y2) = P(797, 604), P(768, 604)
    ax.annotate("", xy=(x2, y2), xytext=(x1, y1), zorder=4.6,
                arrowprops=dict(arrowstyle="-|>", color="#8fb3cf", lw=1.0, mutation_scale=8))
    if text:
        label(ax, (783, 634), text, size=6, color=color, style="italic")


# --- Icons (camera, PIR detector, light points) and dimensions ------------------------------------------------
CAMERA_BODY = [(-0.5, -0.32), (0.18, -0.32), (0.18, 0.32), (-0.5, 0.32)]
CAMERA_LENS = [(0.18, -0.18), (0.55, -0.34), (0.55, 0.34), (0.18, 0.18)]
PIR_BASE = [(-0.45, -0.5), (-0.2, -0.5), (-0.2, 0.5), (-0.45, 0.5)]


def _rotate(local, heading, s, cx, cy):
    """Icon points (unit = size s, icon pointing towards +x) rotated by heading degrees (y up)."""
    c, si = math.cos(math.radians(heading)), math.sin(math.radians(heading))
    return [(cx + s * (x * c - y * si), cy + s * (x * si + y * c)) for (x, y) in local]


def art_camera(cx, cy, heading, s, fc, ec, **kw):
    """Camera: body and lens pointing towards heading."""
    return [Polygon(_rotate(CAMERA_BODY, heading, s, cx, cy), closed=True, facecolor=fc, edgecolor=ec, linewidth=0.8,
                    joinstyle="round", **kw),
            Polygon(_rotate(CAMERA_LENS, heading, s, cx, cy), closed=True, facecolor=ec, edgecolor=ec, linewidth=0.8,
                    joinstyle="round", **kw)]


def art_pir(cx, cy, heading, s, fc, ec, **kw):
    """PIR detector: base at the wall and a dome with the lens pointing towards heading."""
    bx, by = _rotate([(-0.2, 0.0)], heading, s, cx, cy)[0]
    return [Polygon(_rotate(PIR_BASE, heading, s, cx, cy), closed=True, facecolor=ec, edgecolor=ec, linewidth=0.6,
                    **kw),
            Wedge((bx, by), 0.5 * s, heading - 90, heading + 90, facecolor=fc, edgecolor=ec, linewidth=0.8, **kw),
            Wedge((bx, by), 0.27 * s, heading - 90, heading + 90, facecolor="none", edgecolor=ec, linewidth=0.5, **kw)]


def art_downlight(cx, cy, r, **kw):
    """Downlight recessed into the suspended ceiling."""
    return [Circle((cx, cy), r, facecolor="#ffe14d", edgecolor="#8a6d00", linewidth=0.7, **kw),
            Circle((cx, cy), r * 0.38, facecolor="#fffbe0", edgecolor="none", **kw)]


def art_pendant(cx, cy, r, **kw):
    """Pendant lamp: light point symbol (circle with a cross)."""
    d = r * 0.62
    return [Circle((cx, cy), r, facecolor="white", edgecolor="#d62828", linewidth=1.1, **kw),
            Line2D([cx - d, cx + d], [cy - d, cy + d], color="#d62828", lw=1.0, **kw),
            Line2D([cx - d, cx + d], [cy + d, cy - d], color="#d62828", lw=1.0, **kw)]


def art_sconce(cx, cy, r, **kw):
    """Wall lamp (sconce): half circle at the wall (the wall is below the point)."""
    return [Wedge((cx, cy), r, 0, 180, facecolor="#ffd60a", edgecolor="#9a7d00", linewidth=0.8, **kw)]


def add_artists(ax, artists):
    for a in artists:
        if isinstance(a, Line2D):
            ax.add_line(a)
        else:
            ax.add_patch(a)


def camera(ax, xy, heading, s=0.30, fc="#d62828", ec="#5c0a0a", z=12):
    """Camera pointing towards heading (degrees, 0 = right, counterclockwise)."""
    add_artists(ax, art_camera(*P(*xy), heading, s, fc, ec, zorder=z))


def pir(ax, xy, heading, s=0.24, fc="#f08c2e", ec="#7a3d00", z=12):
    add_artists(ax, art_pir(*P(*xy), heading, s, fc, ec, zorder=z))


def downlight(ax, xy, z=11):
    add_artists(ax, art_downlight(*P(*xy), 3.4 * S, zorder=z))


def pendant(ax, xy, z=11):
    add_artists(ax, art_pendant(*P(*xy), 5.5 * S, zorder=z))


def sconce(ax, xy, z=11):
    add_artists(ax, art_sconce(*P(*xy), 6 * S, zorder=z))


class Icon:
    """Legend handle that draws an icon (camera, pir, downlight, pendant, sconce)."""

    def __init__(self, kind, fc=None, ec=None):
        self.kind, self.fc, self.ec = kind, fc, ec


class IconHandler(HandlerBase):
    def create_artists(self, legend, orig, xdescent, ydescent, width, height, fontsize, trans):
        cx, cy = width / 2 - xdescent, height / 2 - ydescent
        if orig.kind == "camera":
            return art_camera(cx, cy, 0, height * 1.75, orig.fc, orig.ec, transform=trans)
        if orig.kind == "pir":
            return art_pir(cx + height * 0.2, cy, 0, height * 1.6, orig.fc, orig.ec, transform=trans)
        if orig.kind == "downlight":
            return art_downlight(cx, cy, height * 0.62, transform=trans)
        if orig.kind == "pendant":
            return art_pendant(cx, cy, height * 0.85, transform=trans)
        if orig.kind == "sconce":
            return art_sconce(cx, cy - height * 0.35, height * 0.9, transform=trans)
        return []


def add_legend(ax, entries, ncol=3, fontsize=7.8):
    """entries: list of (handle, label); an Icon handle draws an icon instead of a marker."""
    return ax.legend([p[0] for p in entries], [p[1] for p in entries], handler_map={Icon: IconHandler()},
                     loc="upper left", bbox_to_anchor=(0.0, -0.01), ncol=ncol, fontsize=fontsize, frameon=False)


DIMENSION_COLOR = {"wall": "#1f4fd8", "opening": "#1c8a3a", "user": "#b00020"}


def dimension(ax, d, size=6.0, z=9):
    """Dimension from the PDF plan: dimension line with arrows, extension lines from the wall edge, value in cm."""
    color = DIMENSION_COLOR[d["kind"]]
    for e, p in ((d["e1"], d["p1"]), (d["e2"], d["p2"])):
        (ex, ey), (px, py) = P(*e), P(*p)
        length = math.hypot(px - ex, py - ey)
        if length > 1e-9:
            ux, uy = (px - ex) / length, (py - ey) / length
            ax.plot([ex, px + ux * 1.5 * S], [ey, py + uy * 1.5 * S], color=color, lw=0.4, alpha=0.75, zorder=z)
    (x1, y1), (x2, y2) = P(*d["p1"]), P(*d["p2"])
    ax.annotate("", xy=(x2, y2), xytext=(x1, y1), zorder=z,
                arrowprops=dict(arrowstyle="<|-|>,head_length=0.5,head_width=0.18", color=color, lw=0.55,
                                shrinkA=0, shrinkB=0, mutation_scale=6))
    tx, ty = P(*d["t"])
    ax.text(tx, ty, d["text"], ha="center", va="center", fontsize=size, color=color, rotation=-d["rot"],
            rotation_mode="anchor", zorder=z + 0.5,
            bbox=dict(boxstyle="round,pad=0.12,rounding_size=0.25", facecolor="white", edgecolor="none", alpha=0.9))


# Aqara temperature and humidity sensors (bathroom and storage room - approximate position)
TEMP = [(560, 585), (345, 341), (180, 445), (342, 611), (850, 228), (508, 336)]


def temp_sensor(ax, xy, z=12):
    x, y = P(*xy)
    ax.plot(x, y, marker="o", markersize=9, markerfacecolor="white", markeredgecolor="#c0392b", markeredgewidth=1.2,
            linestyle="none", zorder=z)
    ax.text(x, y, "T", ha="center", va="center", fontsize=5.5, color="#c0392b", fontweight="bold", zorder=z + 1)


def _noop(*args, **kwargs):
    return None


def draw_base(ax, alpha=1.0, captions=True):
    """Walls, floors, windows, doors, furniture. alpha < 1 fades the furniture under the device layers;
    captions=False skips the furniture and zone captions (room names stay)."""
    lab = label if captions else _noop
    ax.add_patch(Polygon(pts(OUTER), closed=True, facecolor=WALL, edgecolor=WALL, linewidth=1.0, zorder=1))
    room_patch = {}
    for key, poly in ROOMS.items():
        patch = Polygon(pts(poly), closed=True, facecolor=FLOOR_OF.get(key, FLOOR), edgecolor="#2a2a2a",
                        linewidth=0.5, zorder=2)
        ax.add_patch(patch)
        room_patch[key] = patch

    # Bathroom tiles and balcony boards
    bx0, by1 = P(712, 222)
    bx1, by0 = P(925, 344)
    v = bx0
    while v < bx1:
        ln, = ax.plot([v, v], [by0, by1], color="#cad7df", lw=0.5, zorder=2.1)
        ln.set_clip_path(room_patch["lazienka"])
        v += 0.3
    v = by0
    while v < by1:
        ln, = ax.plot([bx0, bx1], [v, v], color="#cad7df", lw=0.5, zorder=2.1)
        ln.set_clip_path(room_patch["lazienka"])
        v += 0.3
    kx0, ky1 = P(848, 600)
    kx1, ky0 = P(998, 685)
    v = kx0
    while v < kx1:
        ln, = ax.plot([v, v], [ky0, ky1], color="#d6d6d6", lw=0.6, zorder=2.1)
        ln.set_clip_path(room_patch["balkon"])
        v += 0.12

    # Windows and the balcony door
    window(ax, 67, 275, 112, 380, "v")
    window(ax, 67, 490, 112, 595, "v")
    window(ax, 580, 645, 705, 688, "h")
    window(ax, 748, 645, 793, 688, "h")
    window(ax, 862, 563, 938, 600, "h")

    # Door openings (the floor covers the wall)
    rect(ax, 575, 232, 650, 266, facecolor=FLOOR, edgecolor="none", z=2.5)
    rect(ax, 391, 362, 399, 418, facecolor=FLOOR, edgecolor="none", z=2.5)
    rect(ax, 699, 287, 713, 343, facecolor=FLOOR, edgecolor="none", z=2.5)
    rect(ax, 432, 351, 485, 359, facecolor=FLOOR, edgecolor="none", z=2.5)
    ax.add_patch(Polygon(pts([(416.4, 443.6), (459.2, 487.1), (439.4, 507.8), (395.3, 465.8)]), closed=True,
                         facecolor=FLOOR, edgecolor="none", zorder=2.5))
    # Interior doors: right-hand, opening towards the living room; entrance door: outwards (into the building corridor)
    door(ax, (650, 232), (590, 232), 90, ccw=False)         # entrance
    door(ax, (398, 362), (398, 418), 90, ccw=True)          # Romek's room
    door(ax, (700, 343), (700, 287), 90, ccw=True)          # bathroom
    door(ax, (485, 358), (432, 358), 90, ccw=True)          # storage room
    door(ax, (416.4, 443.6), (459.2, 487.1), 90, ccw=True)  # office

    # Glass partition with sliding doors
    line(ax, (270, 437), (270, 470), color=GLASS, lw=2.6, z=4)
    line(ax, (270, 612), (270, 643), color=GLASS, lw=2.6, z=4)
    rect(ax, 265.5, 468, 270.5, 546, facecolor="#d9f0fb", edgecolor=GLASS, linewidth=1.1, z=4)
    rect(ax, 269.5, 535, 274.5, 614, facecolor="#d9f0fb", edgecolor=GLASS, linewidth=1.1, z=4)

    a = alpha
    # Romek's room
    rect(ax, 200, 247, 290, 290, facecolor="white", edgecolor="#8a8a8a", linewidth=0.9, alpha=a)
    rect(ax, 226, 250, 287, 287, facecolor="#dfe9f3", edgecolor="#a9bccd", linewidth=0.6, alpha=a)
    rrect(ax, 204, 252, 222, 285, rad=0.04, facecolor="white", edgecolor="#9a9a9a", linewidth=0.6, alpha=a)
    lab(ax, (256, 268), "łóżko", size=6.5)
    wardrobe(ax, 318, 247, 362, 338, a, show_label=captions)
    rect(ax, 112, 247, 148, 428, facecolor=WOOD, edgecolor=WOOD_EDGE, linewidth=0.9, alpha=a)
    lab(ax, (130, 300), "biureczko", size=6.5, rot=90)
    chair(ax, 162, 340, a)

    # Bedroom (bed with a headboard with built-in shelves)
    rect(ax, 130, 527, 235, 643, facecolor="white", edgecolor="#8a8a8a", linewidth=0.9, alpha=a)
    rect(ax, 133, 530, 232, 606, facecolor="#dfe9f3", edgecolor="#a9bccd", linewidth=0.6, alpha=a)
    rrect(ax, 137, 611, 180, 631, rad=0.05, facecolor="white", edgecolor="#9a9a9a", linewidth=0.6, alpha=a)
    rrect(ax, 186, 611, 229, 631, rad=0.05, facecolor="white", edgecolor="#9a9a9a", linewidth=0.6, alpha=a)
    rect(ax, 130, 633, 235, 643, facecolor=WOOD, edgecolor=WOOD_EDGE, linewidth=0.8, alpha=a)
    for xx in (165, 200):
        line(ax, (xx, 633), (xx, 643), color=WOOD_EDGE, lw=0.5, alpha=a)
    lab(ax, (182, 570), "łóżko 180×200", size=6.5)
    rect(ax, 155, 437, 204, 466, facecolor=WOOD, edgecolor=WOOD_EDGE, linewidth=0.9, alpha=a)
    lab(ax, (180, 458), "komoda", size=6)

    # Office
    wardrobe(ax, 278, 437, 365, 472, a, show_label=captions)
    rect(ax, 272, 602, 412, 643, facecolor=WOOD, edgecolor=WOOD_EDGE, linewidth=0.9, alpha=a)
    lab(ax, (342, 631), "biurko (2 stanowiska)", size=6.3)
    chair(ax, 302, 589, a, s=9)
    chair(ax, 374, 589, a, s=9)
    rect(ax, 421, 520, 447, 604, facecolor=WOOD, edgecolor=WOOD_EDGE, linewidth=0.9, alpha=a)
    for yy in range(534, 604, 14):
        line(ax, (421, yy), (447, yy), color=WOOD_EDGE, lw=0.5, alpha=a)
    lab(ax, (434, 562), "regał", size=6, rot=90)
    rect(ax, 412, 606, 447, 643, facecolor=WOOD, edgecolor=WOOD_EDGE, linewidth=0.9, alpha=a)

    # Bathroom (layout from Przemek's sketch): WC frame with bowl, two cabinets, washbasin, walk-in shower, radiator
    bath = LAYERS["bathroom"]
    sanitary = dict(facecolor="white", edgecolor="#8a8a8a", linewidth=0.8, alpha=a)
    frame = bath["wc_frame"]
    rect(ax, *frame, **sanitary)
    lab(ax, ((frame[0] + frame[2]) / 2, (frame[1] + frame[3]) / 2), "stelaż WC", size=4.6)
    for cabinet in bath["cabinets"]:
        rect(ax, *cabinet, **sanitary)
        lab(ax, ((cabinet[0] + cabinet[2]) / 2, (cabinet[1] + cabinet[3]) / 2), "szafka", size=5)
    wc = bath["wc"]
    ax.add_patch(Ellipse(P(wc["cx"], wc["cy"]), 2 * wc["rx"] * S, 2 * wc["ry"] * S, zorder=3, **sanitary))
    lab(ax, (wc["cx"], wc["cy"]), "WC", size=5)
    basin = bath["washbasin"]
    rect(ax, *basin, **sanitary)
    ax.add_patch(Ellipse(P((basin[0] + basin[2]) / 2, (basin[1] + basin[3]) / 2 + 1), (basin[2] - basin[0] - 10) * S,
                         (basin[3] - basin[1] - 7) * S,
                         facecolor="#dfe9f3", edgecolor="#a9bccd", linewidth=0.6, zorder=3.1, alpha=a))
    lab(ax, ((basin[0] + basin[2]) / 2, basin[1] - 6), "umywalka", size=5)
    line(ax, *bath["shower"]["glass"], color=GLASS, lw=2.2, z=4)
    lab(ax, bath["shower"]["label"], "prysznic\nwalk-in", size=5.5)
    radiator = bath["radiator"]
    rect(ax, *radiator, facecolor="#f7c6dc", edgecolor="#d63384", linewidth=0.9, z=3.2)
    lab(ax, ((radiator[0] + radiator[2]) / 2, radiator[1] - 6), "grzejnik", size=5, color="#a4245f")

    # Storage room: washing machine in the left corner right behind the door
    rect(ax, 399, 317, 431, 351, **sanitary)
    ax.add_patch(Circle(P(415, 334), 10 * S, facecolor="#dfe9f3", edgecolor="#8a8a8a", linewidth=0.6, zorder=3.1,
                        alpha=a))
    lab(ax, (415, 311), "pralka", size=5.5)

    # Living room: TV cabinet, corner sofa, coffee table, hallway
    rect(ax, 480, 505, 500, 640, facecolor="#a47e56", edgecolor=WOOD_EDGE, linewidth=0.9, alpha=a)
    rect(ax, 488, 545, 494, 610, facecolor="#1f1f1f", edgecolor="none", alpha=a)
    lab(ax, (507, 578), "TV", size=6, rot=90)
    sofa = [(545, 497), (662, 497), (662, 622), (600, 622), (600, 540), (545, 540)]
    ax.add_patch(Polygon(pts(sofa), closed=True, facecolor="#c7d0d6", edgecolor="#76848d", linewidth=0.9, zorder=3,
                         alpha=a))
    back = [(545, 497), (662, 497), (662, 622), (652, 622), (652, 507), (545, 507)]
    ax.add_patch(Polygon(pts(back), closed=True, facecolor="#98a7b1", edgecolor="none", zorder=3.1, alpha=a))
    rect(ax, 545, 507, 553, 540, facecolor="#98a7b1", edgecolor="none", z=3.1, alpha=a)
    rect(ax, 600, 614, 652, 622, facecolor="#98a7b1", edgecolor="none", z=3.1, alpha=a)
    for (p1, p2) in [((590, 507), (590, 540)), ((622, 507), (622, 540)), ((600, 576), (652, 576))]:
        line(ax, p1, p2, color="#76848d", lw=0.6, alpha=a)
    lab(ax, (600, 524), "narożnik", size=6.5)
    table_xy = P(560, 585)
    ax.add_patch(matplotlib.patches.Circle(table_xy, 13 * S, facecolor=WOOD, edgecolor=WOOD_EDGE, linewidth=0.9,
                                           zorder=3, alpha=a))
    lab(ax, (560, 606), "stolik", size=5.5)

    rect(ax, 735, 498, 807, 622, facecolor=WOOD, edgecolor=WOOD_EDGE, linewidth=0.9, alpha=a)
    lab(ax, (771, 560), "stół", size=6.5)
    for (cx, cy) in [(722, 518), (722, 556), (722, 594), (771, 487), (818, 518), (818, 548)]:
        chair(ax, cx, cy, a)

    wardrobe(ax, 532, 265, 570, 355, a, show_label=captions)
    ac_unit(ax, text="klimatyzator" if captions else None)

    # Kitchenette
    counter = [(852, 322), (925, 318), (965, 563), (935, 560), (918, 548), (893, 352), (852, 352)]
    ax.add_patch(Polygon(pts(counter), closed=True, facecolor="#d6d6d6", edgecolor="#7f7f7f", linewidth=0.9,
                         zorder=3, alpha=a))
    rect(ax, 818, 318, 852, 352, facecolor="#fbfbfb", edgecolor="#7f7f7f", linewidth=0.9, alpha=a)
    lab(ax, (835, 335), "lodówka", size=5.5)
    ang = 7.3
    sx, sy = P(916.5, 383.5)
    w, h = 27 * S, 23 * S
    rotated(ax, FancyBboxPatch((sx - w / 2, sy - h / 2), w, h, boxstyle="round,pad=0,rounding_size=0.04",
                               facecolor="#c9d6df", edgecolor="#6f8796", linewidth=0.8, zorder=3.5, alpha=a),
            (916.5, 383.5), ang)
    rotated(ax, FancyBboxPatch((sx - w * 0.34, sy - h * 0.32), w * 0.68, h * 0.64,
                               boxstyle="round,pad=0,rounding_size=0.03", facecolor="#a8c3d6", edgecolor="#6f8796",
                               linewidth=0.6, zorder=3.6, alpha=a), (916.5, 383.5), ang)
    hob_x, hob_y = P(931, 489.5)
    w, h = 30 * S, 27 * S
    rotated(ax, Rectangle((hob_x - w / 2, hob_y - h / 2), w, h, facecolor="#272727", edgecolor="#b59400", linewidth=0.9,
                          zorder=3.5, alpha=a), (931, 489.5), ang)
    for ox, oy, r in [(-0.12, 0.1, 0.075), (0.12, 0.1, 0.06), (-0.12, -0.1, 0.06), (0.12, -0.1, 0.075)]:
        c = matplotlib.patches.Circle((hob_x + ox, hob_y + oy), r, facecolor="none", edgecolor="#8a8a8a", linewidth=0.7,
                                      zorder=3.7, alpha=a)
        rotated(ax, c, (931, 489.5), ang)
    lab(ax, (888, 386), "zlew", size=6, color="#3f6d8c")
    lab(ax, (896, 490), "płyta", size=6, color="#7a6400")
    lab(ax, (935, 440), "zabudowa kuchenna", size=6, rot=-82)

    # Room and zone labels
    for key, (name, sub, pos) in LABELS.items():
        x, y = P(*pos)
        ax.text(x, y, name, ha="center", va="center", fontsize=10.5, fontweight="bold", color=TXT, zorder=7,
                path_effects=HALO)
        if sub:
            ax.text(x, y - 0.27, sub, ha="center", va="center", fontsize=8, color="#555555", zorder=7,
                    path_effects=HALO)
    lab(ax, (614, 345), "przedpokój", size=7.5, style="italic", color="#6d6d6d")
    lab(ax, (452, 398), "korytarz", size=7.5, style="italic", color="#6d6d6d")
    lab(ax, (862, 452), "aneks\nkuchenny", size=7.5, style="italic", color="#6d6d6d")
    ex, ey = P(621, 213)
    ax.text(ex, ey, "WEJŚCIE", ha="center", va="center", fontsize=7.5, fontweight="bold", color="#5d4037",
            zorder=7, path_effects=HALO)
    return room_patch


def finish(ax, title, subtitle):
    sx, sy = P(112, 718)
    for i in range(4):
        rect_x = sx + i * 0.5
        ax.add_patch(Rectangle((rect_x, sy), 0.5, 0.08, facecolor="black" if i % 2 == 0 else "white",
                               edgecolor="black", linewidth=0.8, zorder=8))
    for i, t in enumerate(["0", "0,5", "1", "1,5", "2 m"]):
        ax.text(sx + i * 0.5, sy - 0.08, t, ha="center", va="top", fontsize=7.5, zorder=8)
    ax.text(0.0, 1.045, title, transform=ax.transAxes, fontsize=14, fontweight="bold", color=TXT, va="bottom",
            ha="left")
    ax.text(0.0, 1.012, subtitle, transform=ax.transAxes, fontsize=8.5, color="#666666", va="bottom", ha="left")
    xmin, ymin = P(55, 760)
    xmax, ymax = P(1045, 160)
    ax.set_xlim(xmin, xmax)
    ax.set_ylim(ymin, ymax)


def new_fig():
    fig, ax = plt.subplots(figsize=(16, 9.4), dpi=200)
    ax.set_aspect("equal")
    ax.axis("off")
    return fig, ax


SUB = ("Schemat odwzorowany z planu PDF (ok. 1,7 cm/px; wymiary w cm — plan wymiarów). Góra rysunku = ściana z drzwiami "
       "wejściowymi. Drzwi wewnętrzne prawe, otwierane do salonu; wejściowe — na zewnątrz.")

# 1) Plan with furniture
fig, ax = new_fig()
draw_base(ax)
finish(ax, "Plan mieszkania — umeblowanie", SUB)
fig.savefig(OUT / "plan_mieszkania.png", bbox_inches="tight", facecolor="white")
plt.close(fig)


# 2) Plan with devices (current state)
def mark(ax, xy, marker, size, fc, ec="black", z=12, lw=0.8):
    x, y = P(*xy)
    ax.plot(x, y, marker=marker, markersize=size, markerfacecolor=fc, markeredgecolor=ec, markeredgewidth=lw,
            linestyle="none", zorder=z)
    return x, y


def tag(ax, xy, text, dx, dy, color="#333333", size=7):
    x, y = P(*xy)
    ax.annotate(text, (x, y), xytext=(x + dx, y + dy), fontsize=size, color=color, zorder=13, ha="center",
                va="center", path_effects=HALO, arrowprops=dict(arrowstyle="-", color=color, lw=0.6))


fig, ax = new_fig()
rooms = draw_base(ax, alpha=0.55)
rx, ry = P(808, 567)
w = Wedge((rx, ry), 9.0, 28, 208, facecolor="#ff5a5f", alpha=0.10, edgecolor="none", zorder=2.8)
ax.add_patch(w)
w.set_clip_path(rooms["salon"])
# Alarm PIR detectors: coverage approx. 110-120 degrees (drawn as 115), approximate range.
# (position, heading, room, range in m, label offset in m)
PIR_ANGLE = 115
PIRS = [((796, 552), 125, "salon", 9.0, (-0.6, 0.3)), ((370, 424), 140, "dziecko", 6.0, (0.55, 0.25)),
        ((381, 458), 253, "biuro", 6.0, (-0.55, -0.32))]
for (xy, face, room, rng, off) in PIRS:
    x, y = P(*xy)
    pw = Wedge((x, y), rng, face - PIR_ANGLE / 2, face + PIR_ANGLE / 2, facecolor="#f4a261", alpha=0.12, edgecolor="none",
               zorder=2.9)
    ax.add_patch(pw)
    pw.set_clip_path(rooms[room])
    pir(ax, xy, face)
    tag(ax, xy, "PIR", off[0], off[1], color="#b05a12")
camera(ax, (808, 567), 118)
tag(ax, (808, 567), "Reolink 180° (280 cm)", 1.15, 0.5, color="#9d0208")
camera(ax, (128, 420), 36, s=0.24, fc="#c3ccd4", ec="#56636f")
tag(ax, (128, 420), "Tapo (klatki i dźwięk dla Alfreda)", 0.95, 0.45, color="#56636f")
mark(ax, (575, 271), "s", 9, "#2e7d32")
tag(ax, (575, 271), "tablet", -0.9, 0.3, color="#1b5e20")
mark(ax, (575, 286), "s", 6, "#6d4c41", ec="white")
tag(ax, (575, 286), "unifon ACO", 0.85, -0.3, color="#5d4037")
mark(ax, (566, 229), "o", 6, "#6d4c41", ec="white")
tag(ax, (566, 229), "przycisk dzwonka (w HA)", -0.75, 0.55, color="#5d4037")
mark(ax, (672, 268), "s", 7, "#4a4a4a", ec="white")
tag(ax, (672, 268), "E1001 (półka)", 0.25, -0.62, color="#333333")
for xy in [(612, 263), (706, 315), (900, 581)]:
    mark(ax, xy, "s", 6, "#7b2cbf", ec="white", lw=0.6)
for xy in TEMP:
    temp_sensor(ax, xy)
for xy in [(490, 520), (150, 638)]:
    mark(ax, xy, "o", 8, "#3cc1e6")
tag(ax, (490, 520), "Echo", 0.65, 0.3, color="#1d7fa3")
tag(ax, (150, 638), "Echo (półka w zagłówku)", 0.35, 0.62, color="#1d7fa3")
mark(ax, (490, 630), "s", 7, "#ffb703")
tag(ax, (490, 630), "Ulanzi", -0.65, -0.1, color="#9a6b00")
mark(ax, (430, 616), "s", 7, "#4a4a4a", ec="white")
tag(ax, (430, 616), "E1002", -0.07, -1.5, color="#333333")
mark(ax, (430, 636), "s", 7, "#34495e", ec="white")
tag(ax, (430, 636), "Dell Wyse (półka przy biurku)", 1.45, -1.45, color="#34495e")
for xy in [(305, 641), (378, 641)]:
    sconce(ax, (xy[0], 643))
tag(ax, (341, 641), "kinkiety Hue", 0.0, -0.42, color="#7a6400")
for xy, txt, off in [((922, 425), "zalanie (zmywarka)", (-1.3, 0.2)), ((415, 334), "zalanie (pralka)", (-0.8, 1.05))]:
    mark(ax, xy, "v", 8, "#1e88e5")
    tag(ax, xy, txt, off[0], off[1], color="#1565c0")
mark(ax, (788, 612), "p", 9, "#e0e0e0", ec="#424242")
tag(ax, (788, 612), "czujnik dymu", -0.2, -1.5, color="#424242")
mark(ax, (860, 291), "s", 6.5, "white", ec="#d63384", lw=1.2)
tag(ax, (860, 291), "gniazdko Aqara (grzałka)", 0.55, -0.62, color="#a4245f")
label(ax, (462, 341), "QNAP · PLC · Kincony\nrouter · switche", size=5.6, color="#555555")

add_legend(ax, [
    (Icon("camera", "#d62828", "#5c0a0a"), "kamera Reolink 180° (pod sufitem)"),
    (Patch(facecolor="#ff5a5f", alpha=0.25), "pole widzenia Reolinka (orientacyjnie)"),
    (Icon("pir", "#f08c2e", "#7a3d00"), "czujka ruchu PIR alarmu (pod sufitem)"),
    (Patch(facecolor="#f4a261", alpha=0.3), "zasięg PIR: ok. 110–120° (orientacyjnie; szkło blokuje podczerwień)"),
    (Icon("camera", "#c3ccd4", "#56636f"), "kamera Tapo (klatki i dźwięk dla Alfreda)"),
    (Line2D([], [], marker="s", color="none", markerfacecolor="#7b2cbf", markeredgecolor="white", markersize=7),
     "kontaktron (wejście, łazienka, balkon)"),
    (Line2D([], [], marker="o", color="none", markerfacecolor="white", markeredgecolor="#c0392b", markersize=8),
     "czujnik temp./wilg. Aqara"),
    (Line2D([], [], marker="s", color="none", markerfacecolor="#2e7d32", markeredgecolor="black", markersize=8),
     "tablet Xiaomi Pad 7 (planowany)"),
    (Line2D([], [], marker="o", color="none", markerfacecolor="#3cc1e6", markeredgecolor="black", markersize=8),
     "Amazon Echo (RTV, sypialnia; co najwyżej głośnik)"),
    (Line2D([], [], marker="s", color="none", markerfacecolor="#ffb703", markeredgecolor="black", markersize=7),
     "Ulanzi TC001 (status Alfreda z MQTT)"),
    (Line2D([], [], marker="s", color="none", markerfacecolor="#4a4a4a", markeredgecolor="white", markersize=7),
     "E-ink E1001, E1002 (pogoda i kalendarz, poza Alfredem)"),
    (Line2D([], [], marker="s", color="none", markerfacecolor="#34495e", markeredgecolor="white", markersize=7),
     "Dell Wyse J4105"),
    (Icon("sconce"), "kinkiety Philips Hue"),
    (Line2D([], [], marker="v", color="none", markerfacecolor="#1e88e5", markeredgecolor="black", markersize=8),
     "czujnik zalania (pod pralką i zmywarką)"),
    (Line2D([], [], marker="p", color="none", markerfacecolor="#e0e0e0", markeredgecolor="#424242", markersize=9),
     "czujnik dymu Aqara"),
    (Line2D([], [], marker="s", color="none", markerfacecolor="#6d4c41", markeredgecolor="white", markersize=7),
     "unifon domofonu ACO INS-UP720B"),
    (Line2D([], [], marker="o", color="none", markerfacecolor="#6d4c41", markeredgecolor="white", markersize=7),
     "przycisk dzwonka przy drzwiach (w HA)"),
    (Line2D([], [], marker="s", color="none", markerfacecolor="white", markeredgecolor="#d63384", markersize=7,
            markeredgewidth=1.2), "gniazdko Aqara — grzałka grzejnika w łazience"),
    (Patch(facecolor="#eef4f9", edgecolor="#5b7c99", linestyle=(0, (3, 2))), "klimatyzator AUX (pod sufitem)"),
])
ax.text(0.0, -0.225, "Kamera Dahua (bez mikrofonu) jest poza mieszkaniem, na korytarzu kamienicy (nie zaznaczona). Reolink i Tapo "
        "nagrywają obraz z dźwiękiem w QVR Pro na QNAP-ie. Położenie zmywarki, "
        "czujników temperatury w łazience i schowku oraz gniazdka Aqara — orientacyjne.\nSypialnia nie ma czujki PIR "
        "(przewodowej nie będzie, ewentualnie bezprzewodowa). Szkło nie przepuszcza podczerwieni, więc czujka w biurze "
        "nie widzi sypialni przy zamkniętych drzwiach przesuwnych.",
        transform=ax.transAxes, fontsize=7.6, color="#555555", va="top", ha="left")
finish(ax, "Plan mieszkania — urządzenia i czujniki (stan obecny)", SUB)
fig.savefig(OUT / "plan_urzadzenia.png", bbox_inches="tight", facecolor="white")
plt.close(fig)

# 3) mmWave proposal on the new base plan
fig, ax = new_fig()
rooms = draw_base(ax, alpha=0.5)
w = Wedge((rx, ry), 8.5, 28, 208, facecolor="#ff6b6b", alpha=0.10, edgecolor="none", zorder=2.8)
ax.add_patch(w)
w.set_clip_path(rooms["salon"])
camera(ax, (808, 567), 118)
tag(ax, (808, 567), "Reolink 180°", 1.0, 0.5, color="#9d0208")
mark(ax, (575, 271), "s", 8, "#2e7d32")
tag(ax, (575, 271), "tablet", -0.9, 0.3, color="#1b5e20")
sensors = [
    ("M1", 182, 640, 90, 4.0, "sypialnia", False, (0.0, -0.32)),
    ("M2", 444, 640, 135, 4.5, "biuro", False, (0.0, -0.32)),
    ("M3", 356, 427, 128, 5.3, "dziecko", False, (0.33, 0.12)),
    ("M4", 762, 344, 80, 3.6, "lazienka", False, (0.0, 0.32)),
    ("M5", 483, 548, 0, 6.0, "salon", False, (-0.4, 0.0)),
    ("M6", 921, 323, 225, 6.0, "salon", False, (0.38, 0.12)),
    ("M7", 530, 366, 200, 4.0, "salon", False, (-0.75, -0.3)),
]
spill = {"M1": ["biuro", "dziecko"], "M2": ["sypialnia", "dziecko"], "M3": ["sypialnia", "biuro", "schowek"],
         "M4": ["salon"], "M6": ["lazienka", "balkon"], "M7": ["dziecko", "biuro", "schowek"]}
for sid, x, y, face, rng, room, optional, off in sensors:
    c = P(x, y)
    col = "#2a9d8f" if not optional else "#7a8a99"
    f = Wedge(c, rng, face - 60, face + 60, facecolor=col, alpha=0.24 if not optional else 0.16, edgecolor="none",
              zorder=3.8)
    ax.add_patch(f)
    f.set_clip_path(rooms[room])
    for other in spill.get(sid, []):
        h = Wedge(c, rng, face - 60, face + 60, facecolor="none", edgecolor=col, hatch="////", linewidth=0.6,
                  alpha=0.7, zorder=3.9)
        ax.add_patch(h)
        h.set_clip_path(rooms[other])
    ax.plot(*c, marker="o", markersize=12, color="#1d6f65" if not optional else "#56636f", markeredgecolor="white",
            markeredgewidth=1.6, zorder=11)
    ax.text(c[0] + off[0], c[1] + off[1], sid + (" (opcja)" if optional else ""), ha="center", va="center",
            fontsize=9, fontweight="bold", color="#0b3d36" if not optional else "#3d4852", zorder=12,
            bbox=dict(boxstyle="round,pad=0.15", facecolor="white", edgecolor="none", alpha=0.85))
acx, acy = P(805, 604)
ax.add_patch(matplotlib.patches.Circle((acx, acy), 0.55, facecolor="none", edgecolor="#d62828", linewidth=1.1,
                                       linestyle=(0, (3, 2)), zorder=12))
tag(ax, (805, 604), "klimatyzator: wykluczyć strefą", -1.2, -0.75, color="#b02a2a")
add_legend(ax, [
    (Icon("camera", "#d62828", "#5c0a0a"), "kamera Reolink 180°"),
    (Patch(facecolor="#ff6b6b", alpha=0.25), "Reolink 180°: pole widzenia (orientacyjnie)"),
    (Patch(facecolor="#2a9d8f", alpha=0.4), "mmWave: zasięg w swoim pomieszczeniu"),
    (Patch(facecolor="none", edgecolor="#2a9d8f", hatch="////"), "wiązka w sąsiednim pomieszczeniu (do zamaskowania)"),
    (Line2D([], [], color=GLASS, lw=3), "szklana ścianka z drzwiami przesuwnymi"),
    (Line2D([], [], marker="o", color="none", markerfacecolor="#1d6f65", markeredgecolor="white", markersize=10),
     "czujnik mmWave (propozycja: Everything Presence Pro; M4 — czujnik obecności)"),
    (Line2D([], [], marker="s", color="none", markerfacecolor="#2e7d32", markeredgecolor="black", markersize=8),
     "tablet przy drzwiach"),
    (Line2D([], [], color="#d62828", lw=1.1, ls=(0, (3, 2))), "ruchome żaluzje klimatyzatora (strefa wykluczona)"),
], fontsize=8)
finish(ax, "Propozycja rozmieszczenia czujników mmWave (całe mieszkanie)", SUB)
fig.savefig(OUT / "schemat_mmwave.png", bbox_inches="tight", facecolor="white")
plt.close(fig)

# 4) Audio node proposal (Alfred's microphones and speakers)
fig, ax = new_fig()
rooms = draw_base(ax, alpha=0.5)
NODE = "#1f6feb"
# Bathroom without microphones (in Romek's room the Tapo camera microphone: commands and transcription)
h = Polygon(pts(ROOMS["lazienka"]), closed=True, facecolor="none", edgecolor="#8a8a8a", hatch="xx", linewidth=0,
            alpha=0.55, zorder=3.7)
ax.add_patch(h)
label(ax, (762, 300), "bez mikrofonów", size=7, color="#6b6b6b", style="italic")
MARKERS = {"conference": ("o", 11), "array": ("H", 12), "satellite": ("D", 9), "tablet": ("s", 10)}
audio_nodes = [
    # (code, x, y, range in m, room, device kind, label offset in m)
    ("A1", 575, 271, 3.0, "salon", "tablet", (0.0, -0.42)),
    ("A2", 771, 560, 2.3, "salon", "conference", (0.0, 0.42)),
    ("A3", 342, 612, 2.3, "biuro", "conference", (0.0, 0.42)),
    ("A4", 925, 440, 3.0, "salon", "satellite", (-0.5, 0.0)),
    ("A5", 490, 540, 4.0, "salon", "array", (0.5, 0.0)),
    ("A6", 215, 638, 3.0, "sypialnia", "satellite", (0.0, 0.45)),
]
for code, x, y, rng, room, kind, off in audio_nodes:
    c = P(x, y)
    area = matplotlib.patches.Circle(c, rng, facecolor=NODE, alpha=0.14, edgecolor="none", zorder=3.8)
    ax.add_patch(area)
    area.set_clip_path(rooms[room])
    edge = matplotlib.patches.Circle(c, rng, facecolor="none", edgecolor=NODE, linewidth=1.0, alpha=0.8, zorder=3.9)
    ax.add_patch(edge)
    edge.set_clip_path(rooms[room])
    mk, ms = MARKERS[kind]
    ax.plot(*c, marker=mk, markersize=ms, color=NODE, markeredgecolor="white", markeredgewidth=1.5, zorder=11)
    ax.text(c[0] + off[0], c[1] + off[1], code, ha="center", va="center", fontsize=9, fontweight="bold", color=NODE,
            zorder=12, bbox=dict(boxstyle="round,pad=0.15", facecolor="white", edgecolor="none", alpha=0.85))
for xy in [(490, 515), (150, 638)]:
    mark(ax, xy, "o", 7, "#b0bec5", ec="#546e7a")
tag(ax, (490, 515), "Echo", -0.75, 0.25, color="#546e7a")
tag(ax, (150, 638), "Echo", -0.25, 0.6, color="#546e7a")
# Camera microphones: A7 Reolink (living room, auxiliary), A8 Tapo (Romek's room)
for code, xy, heading, rng, room, off in [("A7", (808, 567), 118, 4.0, "salon", (0.55, -0.35)),
                                          ("A8", (128, 420), 36, 3.5, "dziecko", (0.5, 0.42))]:
    c = P(*xy)
    for fc, ec, a in ((NODE, "none", 0.10), ("none", NODE, 0.6)):
        circ = matplotlib.patches.Circle(c, rng, facecolor=fc, edgecolor=ec, linewidth=0.9, alpha=a, zorder=3.8,
                                         linestyle=(0, (4, 2)))
        ax.add_patch(circ)
        circ.set_clip_path(rooms[room])
    camera(ax, xy, heading, s=0.26, fc=NODE, ec="#0b3a8f")
    ax.text(c[0] + off[0], c[1] + off[1], code, ha="center", va="center", fontsize=9, fontweight="bold", color=NODE,
            zorder=12, bbox=dict(boxstyle="round,pad=0.15", facecolor="white", edgecolor="none", alpha=0.85))
# Distances from the middle of the table: why one microphone is not enough for the whole open area
for (tx, ty), txt, t, (lx, ly) in [((931, 489.5), "≈ 3,0 m", 0.5, (0.0, 0.18)),
                                   ((916.5, 383.5), "≈ 3,9 m", 0.4, (-0.34, 0.0)),
                                   ((494, 577), "≈ 4,8 m", 0.5, (0.0, 0.18))]:
    (x1, y1), (x2, y2) = P(771, 560), P(tx, ty)
    ax.plot([x1, x2], [y1, y2], color="#555555", lw=0.9, ls=(0, (2, 2)), zorder=10)
    ax.text(x1 + (x2 - x1) * t + lx, y1 + (y2 - y1) * t + ly, txt, ha="center", va="center", fontsize=7.5,
            color="#333333", zorder=12, path_effects=HALO)
add_legend(ax, [
    (Line2D([], [], marker="o", color="none", markerfacecolor=NODE, markeredgecolor="white", markersize=10),
     "mikrofon konferencyjny Jabra Speak2 40"),
    (Line2D([], [], marker="H", color="none", markerfacecolor=NODE, markeredgecolor="white", markersize=11),
     "ReSpeaker XVF3800 z sygnałem z Denona"),
    (Line2D([], [], marker="D", color="none", markerfacecolor=NODE, markeredgecolor="white", markersize=8),
     "satelita Home Assistant Voice"),
    (Line2D([], [], marker="s", color="none", markerfacecolor=NODE, markeredgecolor="white", markersize=9),
     "tablet przy wejściu (planowany)"),
    (Icon("camera", NODE, "#0b3a8f"), "mikrofon kamery: A7 Reolink (pomocniczo), A8 Tapo (pokój Romka)"),
    (Line2D([], [], marker="o", color="none", markerfacecolor="#b0bec5", markeredgecolor="#546e7a", markersize=7),
     "Amazon Echo — co najwyżej głośnik"),
    (Patch(facecolor=NODE, alpha=0.25), "zasięg węzła (orientacyjnie)"),
    (Patch(facecolor="none", edgecolor="#8a8a8a", hatch="xx"), "bez mikrofonów (łazienka)"),
    (Line2D([], [], color="#555555", lw=0.9, ls=(0, (2, 2))), "odległość od środka stołu"),
], fontsize=8)
ax.text(0.0, -0.145,
        "A1 tablet przy wejściu · A2 stół: Jabra Speak2 40 + Raspberry Pi Zero 2 W pod blatem · A3 biuro: Jabra Speak2 40 "
        "na biurku + Dell Wyse na półce · A4 aneks i A6 sypialnia (półka w zagłówku): Home Assistant Voice\n"
        "A5 szafka RTV: ReSpeaker XVF3800 + Brix z sygnałem wzorcowym z Denona · A7, A8: mikrofony kamer (strumień RTSP; "
        "odpowiedź gra najbliższy głośnik albo zegarek). Ciągły nasłuch: salon, biuro, sypialnia, pokój Romka.\n"
        "Zasięgi orientacyjne: Jabra do 2,3 m (dane producenta), XVF3800 do 5 m, pozostałe ok. 3–4 m. Echo: co najwyżej "
        "głośnik. Uzasadnienie i ceny: docs/mikrofony.md.",
        transform=ax.transAxes, fontsize=7.6, color="#555555", va="top", ha="left")
finish(ax, "Propozycja węzłów audio Alfreda", SUB)
fig.savefig(OUT / "schemat_audio.png", bbox_inches="tight", facecolor="white")
plt.close(fig)
# 5) Dimensions from the PDF plan
fig, ax = new_fig()
draw_base(ax, alpha=0.22, captions=False)
for d in LAYERS["dimensions"]:
    dimension(ax, d)
add_legend(ax, [
    (Line2D([], [], color=DIMENSION_COLOR["wall"], lw=1.2), "wymiar ściany (cm)"),
    (Line2D([], [], color=DIMENSION_COLOR["opening"], lw=1.2), "wymiar otworu: okno, drzwi (cm)"),
    (Line2D([], [], color=DIMENSION_COLOR["user"], lw=1.2),
     "270 cm — od ściany z oknem do szklanej ścianki (dopisane przez Przemka)"),
    (Line2D([], [], color=GLASS, lw=3), "szklana ścianka z drzwiami przesuwnymi"),
], fontsize=8)
ax.text(0.0, -0.075, "Liczby przepisane z planu PDF (str. 1; kolory jak w oryginale). Rysunek jest przerysowany z "
        "dokładnością ok. 2–6 cm, więc wymiarem jest liczba, nie długość odcinka na rysunku.",
        transform=ax.transAxes, fontsize=7.6, color="#555555", va="top", ha="left")
finish(ax, "Plan mieszkania — wymiary (cm)", SUB)
fig.savefig(OUT / "plan_wymiary.png", bbox_inches="tight", facecolor="white")
plt.close(fig)

# 6) Lighting: downlights, pendant lamps, wall lamps
fig, ax = new_fig()
draw_base(ax, alpha=0.45)
ROOM_NAMES = {"salon": "salon z aneksem", "dziecko": "pokój Romka", "lazienka": "łazienka", "sypialnia": "sypialnia",
              "biuro": "biuro", "schowek": "schowek"}
for points in LAYERS["downlights"].values():
    for xy in points:
        downlight(ax, xy)
for lamp in LAYERS["pendants"]:
    pendant(ax, lamp["xy"])
SCONCES = [(305, 643), (378, 643)]
for xy in SCONCES:
    sconce(ax, xy)
tag(ax, (341, 641), "kinkiety Hue", 0.0, -0.42, color="#7a6400")
n_downlights = sum(len(v) for v in LAYERS["downlights"].values())
add_legend(ax, [
    (Icon("downlight"), f"oczko fi60 wpuszczane w sufit ({n_downlights} szt.)"),
    (Icon("pendant"), f"lampa wisząca ({len(LAYERS['pendants'])} szt.: pokój Romka, sypialnia, nad stołem)"),
    (Icon("sconce"), f"kinkiet Philips Hue RGB na ścianie ({len(SCONCES)} szt., biuro)"),
], fontsize=8)
ax.text(0.0, -0.06, "Oczka według pomieszczeń: " + " · ".join(
    f"{ROOM_NAMES[k]} {len(v)}" for k, v in sorted(LAYERS["downlights"].items(), key=lambda kv: -len(kv[1]))) +
        ". Sterowanie obwodami: Kincony T16M ze sterownikiem PLC (schowek), kinkiety przez Philips Hue.",
        transform=ax.transAxes, fontsize=7.6, color="#555555", va="top", ha="left")
finish(ax, "Plan mieszkania — oświetlenie",
       "Sufit podwieszany z płyt g-k w całym mieszkaniu. Położenie punktów świetlnych orientacyjne (ze szkicu Przemka).")
fig.savefig(OUT / "plan_oswietlenie.png", bbox_inches="tight", facecolor="white")
plt.close(fig)

# 7) Heating: floor heating loops, bathroom radiator, air conditioner, temperature sensors
fig, ax = new_fig()
rooms = draw_base(ax, alpha=0.3, captions=False)
LOOP_STYLE = {"traditional": ("#e4572e", "---", "~7 cm"), "milled": ("#7b2cbf", "....", "~2 cm")}
for loop in LAYERS["loops"]:
    color, hatch, depth = LOOP_STYLE[loop["type"]]
    ax.add_patch(Polygon(pts(loop["poly"]), closed=True, facecolor=color, edgecolor="none", alpha=0.13, zorder=3.6))
    ax.add_patch(Polygon(pts(loop["poly"]), closed=True, facecolor="none", edgecolor=color, hatch=hatch, linewidth=0,
                         alpha=0.45, zorder=3.7))
    ax.add_patch(Polygon(pts(loop["poly"]), closed=True, facecolor="none", edgecolor=color, linewidth=1.2,
                         linestyle=(0, (5, 2)), zorder=3.8))
    lx, ly = P(*loop["label"])
    ax.text(lx, ly, loop["id"], ha="center", va="center", fontsize=17, fontweight="bold", color=color, zorder=9,
            path_effects=[pe.withStroke(linewidth=3.5, foreground="white")])
    ax.text(lx, ly - 0.36, depth, ha="center", va="center", fontsize=7, color=color, zorder=9, path_effects=HALO)
radiator = LAYERS["bathroom"]["radiator"]
tag(ax, ((radiator[0] + radiator[2]) / 2, radiator[3]), "grzejnik (CO + grzałka)", -1.25, -0.55, color="#a4245f")
mark(ax, (860, 291), "s", 6.5, "white", ec="#d63384", lw=1.2)
tag(ax, (860, 291), "gniazdko Aqara", 0.75, -0.75, color="#a4245f")
for xy in TEMP:
    temp_sensor(ax, xy)
label(ax, (783, 634), "klimatyzator", size=6, color="#5b7c99", style="italic")
add_legend(ax, [
    (Patch(facecolor="#e4572e", alpha=0.35, edgecolor="#e4572e", hatch="---"),
     "podłogówka tradycyjna (rury w jastrychu, ~7 cm pod posadzką): A–E"),
    (Patch(facecolor="#7b2cbf", alpha=0.35, edgecolor="#7b2cbf", hatch="...."),
     "podłogówka frezowana (wylewka samopoziomująca, ~2 cm pod posadzką): F–H"),
    (Patch(facecolor="#f7c6dc", edgecolor="#d63384"), "grzejnik łazienkowy: obieg CO + grzałka elektryczna"),
    (Line2D([], [], marker="s", color="none", markerfacecolor="white", markeredgecolor="#d63384", markersize=7,
            markeredgewidth=1.2), "gniazdko Aqara — sterowanie grzałką (położenie orientacyjne)"),
    (Line2D([], [], marker="o", color="none", markerfacecolor="white", markeredgecolor="#c0392b", markersize=8),
     "czujnik temp./wilg. Aqara"),
    (Patch(facecolor="#eef4f9", edgecolor="#5b7c99", linestyle=(0, (3, 2))), "klimatyzator AUX (pod sufitem)"),
], fontsize=8)
ax.text(0.0, -0.1, "Kocioł Viessmann (tryb pogodowy), rozdzielacz podłogówki z siłownikami i sterownik Kincony KC868-A16v3 "
        "są w kotłowni w piwnicy. Przebieg i granice pętli orientacyjne (ze szkicu Przemka).\nPętle F–H leżą ok. 2 cm "
        "pod posadzką — nie wiercić w podłodze w sypialni, biurze i pokoju Romka (progi, meble, listwy).\n"
        "Ogrzewanie, CWU i grzałka działają niezależnie od Alfreda — Alfred tylko włącza i wyłącza tryb HOLIDAY "
        "w Home Assistant.",
        transform=ax.transAxes, fontsize=7.6, color="#555555", va="top", ha="left")
finish(ax, "Ogrzewanie — pętle podłogówki, grzejnik i klimatyzacja",
       "Pętle A–E: podłogówka tradycyjna pod jastrychem; F–H: podłogówka frezowana w wylewce samopoziomującej.")
fig.savefig(OUT / "schemat_ogrzewanie.png", bbox_inches="tight", facecolor="white")
plt.close(fig)

# Layer data for the interactive plan (single source: layers.json)
(Path(__file__).resolve().parent / "interactive" / "layers.js").write_text(
    "// Generated by docs/plan/generate_plans.py from docs/plan/layers.json \u2014 do not edit by hand.\n"
    "window.PLAN_LAYERS = " + compact_json(LAYERS) + ";\n", encoding="utf-8")
print("ok")
