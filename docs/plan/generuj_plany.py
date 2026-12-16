"""Generuje plany mieszkania do docs/img: umeblowanie, urzadzenia i czujniki, propozycja mmWave.

Uzycie (z katalogu glownego repozytorium):  python docs/plan/generuj_plany.py   (wymaga matplotlib)

Geometria odczytana z rzutu PDF (piksele strony ~1300x920), skala ~1,72 cm/px
(kalibracja: sypialnia+biuro = 20 m2, wymiar 270 cm, salon wychodzi ~45 m2 wobec 46,5 m2).

Te same wspolrzedne ma interaktywny plan z warstwami (docs/plan/interaktywny/dane.js) -
przy zmianie polozenia urzadzen popraw oba pliki.
"""
import math

from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "img"
OUT.mkdir(parents=True, exist_ok=True)

import matplotlib

matplotlib.use("Agg")
import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Arc, FancyBboxPatch, Patch, Polygon, Rectangle, Wedge
from matplotlib.transforms import Affine2D

matplotlib.rcParams["hatch.linewidth"] = 0.6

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
    "lazienka": ("Łazienka", "6,9 m²", (812, 262)),
    "schowek": ("Schowek", "3,1 m²", (445, 292)),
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


def wardrobe(ax, x1, y1, x2, y2, alpha, text="szafa"):
    rect(ax, x1, y1, x2, y2, facecolor=WARD, edgecolor=WOOD_EDGE, linewidth=0.9, alpha=alpha)
    line(ax, (x1, y1), (x2, y2), color=WARD_LINE, lw=0.7, alpha=alpha)
    line(ax, (x1, y2), (x2, y1), color=WARD_LINE, lw=0.7, alpha=alpha)
    tall = (y2 - y1) > 1.5 * (x2 - x1)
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
    """Jednostka wewnetrzna AUX: pod sufitem, na srodku sciany pod kamera, nad naroznikiem stolu."""
    rect(ax, 799, 582, 811, 626, facecolor="#eef4f9", edgecolor=color, linewidth=1.0, linestyle=(0, (3, 2)), z=4.5)
    (x1, y1), (x2, y2) = P(797, 604), P(768, 604)
    ax.annotate("", xy=(x2, y2), xytext=(x1, y1), zorder=4.6,
                arrowprops=dict(arrowstyle="-|>", color="#8fb3cf", lw=1.0, mutation_scale=8))
    if text:
        label(ax, (783, 634), text, size=6, color=color, style="italic")


def draw_base(ax, alpha=1.0):
    """Sciany, podlogi, okna, drzwi, meble. alpha < 1 wycisza meble pod warstwy z urzadzeniami."""
    ax.add_patch(Polygon(pts(OUTER), closed=True, facecolor=WALL, edgecolor=WALL, linewidth=1.0, zorder=1))
    room_patch = {}
    for key, poly in ROOMS.items():
        patch = Polygon(pts(poly), closed=True, facecolor=FLOOR_OF.get(key, FLOOR), edgecolor="#2a2a2a",
                        linewidth=0.5, zorder=2)
        ax.add_patch(patch)
        room_patch[key] = patch

    # Plytki w lazience i deski na balkonie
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

    # Okna i drzwi balkonowe
    window(ax, 67, 275, 112, 380, "v")
    window(ax, 67, 490, 112, 595, "v")
    window(ax, 580, 645, 705, 688, "h")
    window(ax, 748, 645, 793, 688, "h")
    window(ax, 862, 563, 938, 600, "h")

    # Otwory drzwiowe (podloga przykrywa sciane)
    rect(ax, 575, 232, 650, 266, facecolor=FLOOR, edgecolor="none", z=2.5)
    rect(ax, 391, 362, 399, 418, facecolor=FLOOR, edgecolor="none", z=2.5)
    rect(ax, 699, 287, 713, 343, facecolor=FLOOR, edgecolor="none", z=2.5)
    rect(ax, 432, 351, 485, 359, facecolor=FLOOR, edgecolor="none", z=2.5)
    ax.add_patch(Polygon(pts([(416.4, 443.6), (459.2, 487.1), (439.4, 507.8), (395.3, 465.8)]), closed=True,
                         facecolor=FLOOR, edgecolor="none", zorder=2.5))
    door(ax, (650, 266), (590, 266), 90, ccw=True)          # wejsciowe
    door(ax, (395, 418), (395, 362), 30, ccw=True)          # pokoj Romka
    door(ax, (706, 343), (706, 287), 30, ccw=False)         # lazienka
    door(ax, (485, 355), (432, 355), 30, ccw=True)          # schowek
    door(ax, (439.4, 507.8), (395.3, 465.8), 30, ccw=True)  # biuro

    # Szklana scianka z drzwiami przesuwnymi
    line(ax, (270, 437), (270, 470), color=GLASS, lw=2.6, z=4)
    line(ax, (270, 612), (270, 643), color=GLASS, lw=2.6, z=4)
    rect(ax, 265.5, 468, 270.5, 546, facecolor="#d9f0fb", edgecolor=GLASS, linewidth=1.1, z=4)
    rect(ax, 269.5, 535, 274.5, 614, facecolor="#d9f0fb", edgecolor=GLASS, linewidth=1.1, z=4)

    a = alpha
    # Pokoj Romka
    rect(ax, 200, 247, 290, 290, facecolor="white", edgecolor="#8a8a8a", linewidth=0.9, alpha=a)
    rect(ax, 226, 250, 287, 287, facecolor="#dfe9f3", edgecolor="#a9bccd", linewidth=0.6, alpha=a)
    rrect(ax, 204, 252, 222, 285, rad=0.04, facecolor="white", edgecolor="#9a9a9a", linewidth=0.6, alpha=a)
    label(ax, (256, 268), "łóżko", size=6.5)
    wardrobe(ax, 318, 247, 362, 338, a)
    rect(ax, 112, 247, 148, 428, facecolor=WOOD, edgecolor=WOOD_EDGE, linewidth=0.9, alpha=a)
    label(ax, (130, 300), "biureczko", size=6.5, rot=90)
    chair(ax, 162, 340, a)

    # Sypialnia (lozko z zaglowkiem z wbudowanymi poleczkami)
    rect(ax, 130, 527, 235, 643, facecolor="white", edgecolor="#8a8a8a", linewidth=0.9, alpha=a)
    rect(ax, 133, 530, 232, 606, facecolor="#dfe9f3", edgecolor="#a9bccd", linewidth=0.6, alpha=a)
    rrect(ax, 137, 611, 180, 631, rad=0.05, facecolor="white", edgecolor="#9a9a9a", linewidth=0.6, alpha=a)
    rrect(ax, 186, 611, 229, 631, rad=0.05, facecolor="white", edgecolor="#9a9a9a", linewidth=0.6, alpha=a)
    rect(ax, 130, 633, 235, 643, facecolor=WOOD, edgecolor=WOOD_EDGE, linewidth=0.8, alpha=a)
    for xx in (165, 200):
        line(ax, (xx, 633), (xx, 643), color=WOOD_EDGE, lw=0.5, alpha=a)
    label(ax, (182, 570), "łóżko 180×200", size=6.5)
    rect(ax, 155, 437, 204, 466, facecolor=WOOD, edgecolor=WOOD_EDGE, linewidth=0.9, alpha=a)
    label(ax, (180, 458), "komoda", size=6)

    # Biuro
    wardrobe(ax, 278, 437, 365, 472, a)
    rect(ax, 272, 602, 412, 643, facecolor=WOOD, edgecolor=WOOD_EDGE, linewidth=0.9, alpha=a)
    label(ax, (342, 631), "biurko (2 stanowiska)", size=6.3)
    chair(ax, 302, 589, a, s=9)
    chair(ax, 374, 589, a, s=9)
    rect(ax, 421, 520, 447, 604, facecolor=WOOD, edgecolor=WOOD_EDGE, linewidth=0.9, alpha=a)
    for yy in range(534, 604, 14):
        line(ax, (421, yy), (447, yy), color=WOOD_EDGE, lw=0.5, alpha=a)
    label(ax, (434, 562), "regał", size=6, rot=90)
    rect(ax, 412, 606, 447, 643, facecolor=WOOD, edgecolor=WOOD_EDGE, linewidth=0.9, alpha=a)

    # Wymiar 270 cm
    (dx1, dy), (dx2, _) = P(112, 488), P(270, 488)
    ax.annotate("", xy=(dx1, dy), xytext=(dx2, dy), zorder=6,
                arrowprops=dict(arrowstyle="<->", color="#6b6b6b", lw=0.8, shrinkA=0, shrinkB=0))
    ax.text((dx1 + dx2) / 2, dy + 0.06, "270 cm", ha="center", va="bottom", fontsize=6.5, color="#6b6b6b",
            zorder=6, path_effects=HALO)

    # Salon: RTV, naroznik, stol, przedpokoj
    rect(ax, 480, 505, 500, 640, facecolor="#a47e56", edgecolor=WOOD_EDGE, linewidth=0.9, alpha=a)
    rect(ax, 488, 545, 494, 610, facecolor="#1f1f1f", edgecolor="none", alpha=a)
    label(ax, (507, 578), "TV", size=6, rot=90)
    sofa = [(545, 497), (662, 497), (662, 622), (600, 622), (600, 540), (545, 540)]
    ax.add_patch(Polygon(pts(sofa), closed=True, facecolor="#c7d0d6", edgecolor="#76848d", linewidth=0.9, zorder=3,
                         alpha=a))
    back = [(545, 497), (662, 497), (662, 622), (652, 622), (652, 507), (545, 507)]
    ax.add_patch(Polygon(pts(back), closed=True, facecolor="#98a7b1", edgecolor="none", zorder=3.1, alpha=a))
    rect(ax, 545, 507, 553, 540, facecolor="#98a7b1", edgecolor="none", z=3.1, alpha=a)
    rect(ax, 600, 614, 652, 622, facecolor="#98a7b1", edgecolor="none", z=3.1, alpha=a)
    for (p1, p2) in [((590, 507), (590, 540)), ((622, 507), (622, 540)), ((600, 576), (652, 576))]:
        line(ax, p1, p2, color="#76848d", lw=0.6, alpha=a)
    label(ax, (600, 524), "narożnik", size=6.5)
    table_xy = P(560, 585)
    ax.add_patch(matplotlib.patches.Circle(table_xy, 13 * S, facecolor=WOOD, edgecolor=WOOD_EDGE, linewidth=0.9,
                                           zorder=3, alpha=a))
    label(ax, (560, 606), "stolik", size=5.5)

    rect(ax, 735, 498, 807, 622, facecolor=WOOD, edgecolor=WOOD_EDGE, linewidth=0.9, alpha=a)
    label(ax, (771, 560), "stół", size=6.5)
    for (cx, cy) in [(722, 518), (722, 556), (722, 594), (771, 487), (818, 518), (818, 548)]:
        chair(ax, cx, cy, a)

    wardrobe(ax, 532, 265, 570, 355, a)
    ac_unit(ax)

    # Aneks kuchenny
    counter = [(852, 322), (925, 318), (965, 563), (935, 560), (918, 548), (893, 352), (852, 352)]
    ax.add_patch(Polygon(pts(counter), closed=True, facecolor="#d6d6d6", edgecolor="#7f7f7f", linewidth=0.9,
                         zorder=3, alpha=a))
    rect(ax, 818, 318, 852, 352, facecolor="#fbfbfb", edgecolor="#7f7f7f", linewidth=0.9, alpha=a)
    label(ax, (835, 335), "lodówka", size=5.5)
    ang = 7.3
    sx, sy = P(916.5, 383.5)
    w, h = 27 * S, 23 * S
    rotated(ax, FancyBboxPatch((sx - w / 2, sy - h / 2), w, h, boxstyle="round,pad=0,rounding_size=0.04",
                               facecolor="#c9d6df", edgecolor="#6f8796", linewidth=0.8, zorder=3.5, alpha=a),
            (916.5, 383.5), ang)
    rotated(ax, FancyBboxPatch((sx - w * 0.34, sy - h * 0.32), w * 0.68, h * 0.64,
                               boxstyle="round,pad=0,rounding_size=0.03", facecolor="#a8c3d6", edgecolor="#6f8796",
                               linewidth=0.6, zorder=3.6, alpha=a), (916.5, 383.5), ang)
    cxk, cyk = P(931, 489.5)
    w, h = 30 * S, 27 * S
    rotated(ax, Rectangle((cxk - w / 2, cyk - h / 2), w, h, facecolor="#272727", edgecolor="#b59400", linewidth=0.9,
                          zorder=3.5, alpha=a), (931, 489.5), ang)
    for ox, oy, r in [(-0.12, 0.1, 0.075), (0.12, 0.1, 0.06), (-0.12, -0.1, 0.06), (0.12, -0.1, 0.075)]:
        c = matplotlib.patches.Circle((cxk + ox, cyk + oy), r, facecolor="none", edgecolor="#8a8a8a", linewidth=0.7,
                                      zorder=3.7, alpha=a)
        rotated(ax, c, (931, 489.5), ang)
    label(ax, (888, 386), "zlew", size=6, color="#3f6d8c")
    label(ax, (896, 490), "płyta", size=6, color="#7a6400")
    label(ax, (935, 440), "zabudowa kuchenna", size=6, rot=-82)

    # Etykiety pomieszczen i stref
    for key, (name, sub, pos) in LABELS.items():
        x, y = P(*pos)
        ax.text(x, y, name, ha="center", va="center", fontsize=10.5, fontweight="bold", color=TXT, zorder=7,
                path_effects=HALO)
        if sub:
            ax.text(x, y - 0.27, sub, ha="center", va="center", fontsize=8, color="#555555", zorder=7,
                    path_effects=HALO)
    label(ax, (614, 345), "przedpokój", size=7.5, style="italic", color="#6d6d6d")
    label(ax, (452, 398), "korytarz", size=7.5, style="italic", color="#6d6d6d")
    label(ax, (862, 452), "aneks\nkuchenny", size=7.5, style="italic", color="#6d6d6d")
    ex, ey = P(612, 224)
    ax.text(ex, ey + 0.05, "WEJŚCIE", ha="center", va="bottom", fontsize=8, fontweight="bold", color="#5d4037",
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
    xmax, ymax = P(1045, 178)
    ax.set_xlim(xmin, xmax)
    ax.set_ylim(ymin, ymax)


def new_fig():
    fig, ax = plt.subplots(figsize=(16, 9.4), dpi=200)
    ax.set_aspect("equal")
    ax.axis("off")
    return fig, ax


SUB = ("Schemat odwzorowany z planu PDF (wymiary przybliżone, ok. 1,7 cm/px). Góra rysunku = ściana z drzwiami "
       "wejściowymi; kierunki otwierania drzwi orientacyjne.")

# 1) Plan z umeblowaniem
fig, ax = new_fig()
draw_base(ax)
finish(ax, "Plan mieszkania — umeblowanie", SUB)
fig.savefig(OUT / "plan_mieszkania.png", bbox_inches="tight", facecolor="white")
plt.close(fig)


# 2) Plan z urzadzeniami (stan obecny)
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
for (xy, face, room, rng) in [((796, 552), 125, "salon", 9.0), ((370, 424), 140, "dziecko", 6.0),
                              ((430, 507), 210, "biuro", 6.0)]:
    x, y = P(*xy)
    pw = Wedge((x, y), rng, face - 45, face + 45, facecolor="#f4a261", alpha=0.12, edgecolor="none", zorder=2.9)
    ax.add_patch(pw)
    pw.set_clip_path(rooms[room])
    mark(ax, xy, "h", 9, "#f08c2e")
mark(ax, (808, 567), "*", 19, "#d62828")
tag(ax, (808, 567), "Reolink 180° (280 cm)", 1.15, 0.5, color="#9d0208")
tag(ax, (796, 552), "PIR", -0.55, 0.35, color="#b05a12")
tag(ax, (370, 424), "PIR", 0.55, 0.25, color="#b05a12")
tag(ax, (430, 507), "PIR", 0.45, 0.35, color="#b05a12")
mark(ax, (575, 271), "s", 9, "#2e7d32")
tag(ax, (575, 271), "tablet", -0.9, 0.3, color="#1b5e20")
mark(ax, (575, 286), "s", 6, "#6d4c41", ec="white")
tag(ax, (575, 286), "unifon ACO", 0.85, -0.3, color="#5d4037")
mark(ax, (662, 226), "o", 6, "#6d4c41", ec="white")
tag(ax, (662, 226), "przycisk dzwonka (w HA)", -0.25, 0.76, color="#5d4037")
mark(ax, (128, 420), "X", 9, "#8d99a6")
tag(ax, (128, 420), "Tapo (poza Alfredem)", 0.95, 0.45, color="#56636f")
for xy in [(612, 263), (706, 315), (900, 581)]:
    mark(ax, xy, "s", 6, "#7b2cbf", ec="white", lw=0.6)
for xy in [(560, 585), (345, 341), (180, 445), (342, 611), (850, 226), (508, 336)]:
    x, y = mark(ax, xy, "o", 9, "white", ec="#c0392b", lw=1.2)
    ax.text(x, y, "T", ha="center", va="center", fontsize=5.5, color="#c0392b", fontweight="bold", zorder=13)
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
    mark(ax, xy, "o", 7, "#ffd60a", ec="#9a7d00")
tag(ax, (341, 641), "kinkiety Hue", 0.0, -0.42, color="#7a6400")
for xy, txt, off in [((922, 425), "zalanie (zmywarka)", (-1.3, 0.2)), ((414, 262), "zalanie (pralka)", (0.35, 1.0))]:
    mark(ax, xy, "v", 8, "#1e88e5")
    tag(ax, xy, txt, off[0], off[1], color="#1565c0")
mark(ax, (788, 612), "p", 9, "#e0e0e0", ec="#424242")
tag(ax, (788, 612), "czujnik dymu", -0.2, -1.5, color="#424242")
label(ax, (455, 339), "QNAP · PLC · Kincony\nrouter · switche", size=5.6, color="#555555")

legend = [
    Line2D([], [], marker="*", color="none", markerfacecolor="#d62828", markeredgecolor="black", markersize=13,
           label="kamera Reolink 180°"),
    Patch(facecolor="#ff5a5f", alpha=0.25, label="pole widzenia Reolinka (orientacyjnie)"),
    Line2D([], [], marker="h", color="none", markerfacecolor="#f08c2e", markeredgecolor="black", markersize=9,
           label="czujka ruchu PIR alarmu (pod sufitem)"),
    Patch(facecolor="#f4a261", alpha=0.3, label="zasięg PIR (orientacyjnie; szkło blokuje podczerwień)"),
    Line2D([], [], marker="s", color="none", markerfacecolor="#7b2cbf", markeredgecolor="white", markersize=7,
           label="kontaktron (wejście, łazienka, balkon)"),
    Line2D([], [], marker="o", color="none", markerfacecolor="white", markeredgecolor="#c0392b", markersize=8,
           label="czujnik temp./wilg. Aqara"),
    Line2D([], [], marker="s", color="none", markerfacecolor="#2e7d32", markeredgecolor="black", markersize=8,
           label="tablet Xiaomi Pad 7 (planowany)"),
    Line2D([], [], marker="X", color="none", markerfacecolor="#8d99a6", markeredgecolor="black", markersize=8,
           label="kamera Tapo (wyłączona z Alfreda)"),
    Line2D([], [], marker="o", color="none", markerfacecolor="#3cc1e6", markeredgecolor="black", markersize=8,
           label="Amazon Echo (RTV, sypialnia; co najwyżej głośnik)"),
    Line2D([], [], marker="s", color="none", markerfacecolor="#ffb703", markeredgecolor="black", markersize=7,
           label="Ulanzi TC001"),
    Line2D([], [], marker="s", color="none", markerfacecolor="#4a4a4a", markeredgecolor="white", markersize=7,
           label="E-ink E1002"),
    Line2D([], [], marker="s", color="none", markerfacecolor="#34495e", markeredgecolor="white", markersize=7,
           label="Dell Wyse J4105"),
    Line2D([], [], marker="o", color="none", markerfacecolor="#ffd60a", markeredgecolor="#9a7d00", markersize=7,
           label="kinkiety Philips Hue"),
    Line2D([], [], marker="v", color="none", markerfacecolor="#1e88e5", markeredgecolor="black", markersize=8,
           label="czujnik zalania (pod pralką i zmywarką)"),
    Line2D([], [], marker="p", color="none", markerfacecolor="#e0e0e0", markeredgecolor="#424242", markersize=9,
           label="czujnik dymu Aqara"),
    Line2D([], [], marker="s", color="none", markerfacecolor="#6d4c41", markeredgecolor="white", markersize=7,
           label="unifon domofonu ACO INS-UP720B"),
    Line2D([], [], marker="o", color="none", markerfacecolor="#6d4c41", markeredgecolor="white", markersize=7,
           label="przycisk dzwonka przy drzwiach (w HA)"),
    Patch(facecolor="#eef4f9", edgecolor="#5b7c99", linestyle=(0, (3, 2)), label="klimatyzator AUX (pod sufitem)"),
]
ax.legend(handles=legend, loc="upper left", bbox_to_anchor=(0.0, -0.01), ncol=3, fontsize=7.8, frameon=False)
ax.text(0.0, -0.205, "Bez pozycji na planie: E-ink E1001 (półka przy wejściu). Kamera Dahua jest poza mieszkaniem, na korytarzu "
        "kamienicy (nie zaznaczona). Położenie pralki, zmywarki i czujników temperatury w łazience i schowku — "
        "orientacyjne.\nSypialnia nie ma czujki PIR (przewodowej nie będzie, ewentualnie bezprzewodowa). Szkło nie "
        "przepuszcza podczerwieni, więc czujka w biurze nie widzi sypialni przy zamkniętych drzwiach przesuwnych.",
        transform=ax.transAxes, fontsize=7.6, color="#555555", va="top", ha="left")
finish(ax, "Plan mieszkania — urządzenia i czujniki (stan obecny)", SUB)
fig.savefig(OUT / "plan_urzadzenia.png", bbox_inches="tight", facecolor="white")
plt.close(fig)

# 3) Propozycja mmWave na nowym podkladzie
fig, ax = new_fig()
rooms = draw_base(ax, alpha=0.5)
w = Wedge((rx, ry), 8.5, 28, 208, facecolor="#ff6b6b", alpha=0.10, edgecolor="none", zorder=2.8)
ax.add_patch(w)
w.set_clip_path(rooms["salon"])
mark(ax, (808, 567), "*", 18, "#d62828")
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
legend = [
    Patch(facecolor="#ff6b6b", alpha=0.25, label="Reolink 180°: pole widzenia (orientacyjnie)"),
    Patch(facecolor="#2a9d8f", alpha=0.4, label="mmWave: zasięg w swoim pomieszczeniu"),
    Patch(facecolor="none", edgecolor="#2a9d8f", hatch="////", label="wiązka w sąsiednim pomieszczeniu (do zamaskowania)"),
    Line2D([], [], color=GLASS, lw=3, label="szklana ścianka z drzwiami przesuwnymi"),
    Line2D([], [], marker="o", color="none", markerfacecolor="#1d6f65", markeredgecolor="white", markersize=10,
           label="czujnik mmWave (propozycja: Everything Presence Pro; M4 — czujnik obecności)"),
    Line2D([], [], marker="s", color="none", markerfacecolor="#2e7d32", markeredgecolor="black", markersize=8,
           label="tablet przy drzwiach"),
    Line2D([], [], color="#d62828", lw=1.1, ls=(0, (3, 2)), label="ruchome żaluzje klimatyzatora (strefa wykluczona)"),
]
ax.legend(handles=legend, loc="upper left", bbox_to_anchor=(0.0, -0.01), ncol=3, fontsize=8, frameon=False)
finish(ax, "Propozycja rozmieszczenia czujników mmWave (całe mieszkanie)", SUB)
fig.savefig(OUT / "schemat_mmwave.png", bbox_inches="tight", facecolor="white")
plt.close(fig)

# 4) Propozycja wezlow audio (mikrofony i glosniki Alfreda)
fig, ax = new_fig()
rooms = draw_base(ax, alpha=0.5)
NODE = "#1f6feb"
# Strefy bez mikrofonow (prywatnosc): pokoj Romka i lazienka
for room in ("dziecko", "lazienka"):
    h = Polygon(pts(ROOMS[room]), closed=True, facecolor="none", edgecolor="#8a8a8a", hatch="xx", linewidth=0,
                alpha=0.55, zorder=3.7)
    ax.add_patch(h)
label(ax, (250, 400), "bez mikrofonów", size=7, color="#6b6b6b", style="italic")
label(ax, (762, 322), "bez mikrofonów", size=7, color="#6b6b6b", style="italic")
MARKERS = {"konf": ("o", 11), "macierz": ("H", 12), "satelita": ("D", 9), "tablet": ("s", 10)}
audio_nodes = [
    # (kod, x, y, zasieg w m, pomieszczenie, rodzaj urzadzenia, przesuniecie etykiety w m)
    ("A1", 575, 271, 3.0, "salon", "tablet", (0.0, -0.42)),
    ("A2", 771, 560, 2.3, "salon", "konf", (0.0, 0.42)),
    ("A3", 342, 612, 2.3, "biuro", "konf", (0.0, 0.42)),
    ("A4", 925, 440, 3.0, "salon", "satelita", (-0.5, 0.0)),
    ("A5", 490, 540, 4.0, "salon", "macierz", (0.5, 0.0)),
    ("A6", 215, 638, 3.0, "sypialnia", "satelita", (0.0, 0.45)),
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
# Odleglosci od srodka stolu: dlaczego jeden mikrofon nie wystarczy na cala strefe otwarta
for (tx, ty), txt, t, (lx, ly) in [((931, 489.5), "≈ 3,0 m", 0.5, (0.0, 0.18)),
                                   ((916.5, 383.5), "≈ 3,9 m", 0.4, (-0.34, 0.0)),
                                   ((494, 577), "≈ 4,8 m", 0.5, (0.0, 0.18))]:
    (x1, y1), (x2, y2) = P(771, 560), P(tx, ty)
    ax.plot([x1, x2], [y1, y2], color="#555555", lw=0.9, ls=(0, (2, 2)), zorder=10)
    ax.text(x1 + (x2 - x1) * t + lx, y1 + (y2 - y1) * t + ly, txt, ha="center", va="center", fontsize=7.5,
            color="#333333", zorder=12, path_effects=HALO)
legend = [
    Line2D([], [], marker="o", color="none", markerfacecolor=NODE, markeredgecolor="white", markersize=10,
           label="mikrofon konferencyjny Jabra Speak2 40"),
    Line2D([], [], marker="H", color="none", markerfacecolor=NODE, markeredgecolor="white", markersize=11,
           label="ReSpeaker XVF3800 z sygnałem z Denona"),
    Line2D([], [], marker="D", color="none", markerfacecolor=NODE, markeredgecolor="white", markersize=8,
           label="satelita Home Assistant Voice"),
    Line2D([], [], marker="s", color="none", markerfacecolor=NODE, markeredgecolor="white", markersize=9,
           label="tablet przy wejściu (planowany)"),
    Line2D([], [], marker="o", color="none", markerfacecolor="#b0bec5", markeredgecolor="#546e7a", markersize=7,
           label="Amazon Echo — co najwyżej głośnik"),
    Patch(facecolor=NODE, alpha=0.25, label="zasięg węzła (orientacyjnie)"),
    Patch(facecolor="none", edgecolor="#8a8a8a", hatch="xx", label="bez mikrofonów"),
    Line2D([], [], color="#555555", lw=0.9, ls=(0, (2, 2)), label="odległość od środka stołu"),
]
ax.legend(handles=legend, loc="upper left", bbox_to_anchor=(0.0, -0.01), ncol=3, fontsize=8, frameon=False)
ax.text(0.0, -0.125,
        "A1 tablet przy wejściu · A2 stół: Jabra Speak2 40 + Raspberry Pi Zero 2 W pod blatem · A3 biuro: Jabra Speak2 40 "
        "na biurku + Dell Wyse na półce · A4 aneks i A6 sypialnia (półka w zagłówku): Home Assistant Voice\n"
        "A5 szafka RTV: ReSpeaker XVF3800 + Brix z sygnałem wzorcowym z Denona. Wszystkie węzły słuchają w sposób ciągły "
        "(salon, biuro, sypialnia). Zasięgi orientacyjne: Jabra do 2,3 m (dane producenta), XVF3800 do 5 m,\n"
        "pozostałe ok. 3 m. Echo: co najwyżej głośnik. Uzasadnienie i ceny: docs/mikrofony.md.",
        transform=ax.transAxes, fontsize=7.6, color="#555555", va="top", ha="left")
finish(ax, "Propozycja węzłów audio Alfreda", SUB)
fig.savefig(OUT / "schemat_audio.png", bbox_inches="tight", facecolor="white")
plt.close(fig)
print("ok")
