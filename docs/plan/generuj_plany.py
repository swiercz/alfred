"""Generuje plany mieszkania do docs/img: umeblowanie, urzadzenia i czujniki, wymiary, oswietlenie,
ogrzewanie, propozycje mmWave i audio. Zapisuje tez docs/plan/interaktywny/warstwy.js.

Uzycie (z katalogu glownego repozytorium):  python docs/plan/generuj_plany.py   (wymaga matplotlib)

Geometria odczytana z rzutu PDF (piksele strony ~1300x920), skala ~1,72 cm/px
(kalibracja: sypialnia+biuro = 20 m2, wymiar 270 cm, salon wychodzi ~45 m2 wobec 46,5 m2).

Wymiary, punkty swietlne, petle podlogowki i rozklad lazienki sa w docs/plan/warstwy.json - jedno zrodlo
dla obrazow PNG i planu interaktywnego (skrypt przepisuje je do interaktywny/warstwy.js).
Urzadzenia maja te same wspolrzedne w interaktywnym planie (docs/plan/interaktywny/dane.js) -
przy zmianie polozenia urzadzen popraw oba pliki.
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

# Wymiary, punkty świetlne, pętle podłogówki i rozkład łazienki (wspólne z planem interaktywnym)
DANE = json.loads((Path(__file__).resolve().parent / "warstwy.json").read_text(encoding="utf-8"))


def zwarty_json(d):
    """JSON z jednym elementem list i słowników najwyższego poziomu w linii (czytelne różnice w gicie)."""
    linie = []
    for i, (k, v) in enumerate(d.items()):
        kon = "," if i < len(d) - 1 else ""
        if isinstance(v, list):
            el = ["  " + json.dumps(e, ensure_ascii=False) for e in v]
            linie.append(f" {json.dumps(k)}: [\n" + ",\n".join(el) + f"\n ]{kon}")
        elif isinstance(v, dict):
            el = [f"  {json.dumps(kk, ensure_ascii=False)}: {json.dumps(vv, ensure_ascii=False)}" for kk, vv in v.items()]
            linie.append(f" {json.dumps(k)}: {{\n" + ",\n".join(el) + f"\n }}{kon}")
        else:
            linie.append(f" {json.dumps(k)}: {json.dumps(v, ensure_ascii=False)}{kon}")
    return "{\n" + "\n".join(linie) + "\n}"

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


def wardrobe(ax, x1, y1, x2, y2, alpha, text="szafa", opis=True):
    rect(ax, x1, y1, x2, y2, facecolor=WARD, edgecolor=WOOD_EDGE, linewidth=0.9, alpha=alpha)
    line(ax, (x1, y1), (x2, y2), color=WARD_LINE, lw=0.7, alpha=alpha)
    line(ax, (x1, y2), (x2, y1), color=WARD_LINE, lw=0.7, alpha=alpha)
    tall = (y2 - y1) > 1.5 * (x2 - x1)
    if opis:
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


# --- Ikony (kamera, czujka PIR, punkty swietlne) i wymiary ---------------------------------------------------
KAMERA_KORPUS = [(-0.5, -0.32), (0.18, -0.32), (0.18, 0.32), (-0.5, 0.32)]
KAMERA_OBIEKTYW = [(0.18, -0.18), (0.55, -0.34), (0.55, 0.34), (0.18, 0.18)]
PIR_PODSTAWA = [(-0.45, -0.5), (-0.2, -0.5), (-0.2, 0.5), (-0.45, 0.5)]


def _obrot(lokalne, kier, s, cx, cy):
    """Punkty ikony (jednostka = rozmiar s, ikona skierowana w +x) obrocone o kier stopni (y w gore)."""
    c, si = math.cos(math.radians(kier)), math.sin(math.radians(kier))
    return [(cx + s * (x * c - y * si), cy + s * (x * si + y * c)) for (x, y) in lokalne]


def art_kamera(cx, cy, kier, s, fc, ec, **kw):
    """Kamera: korpus i obiektyw skierowany w strone kier."""
    return [Polygon(_obrot(KAMERA_KORPUS, kier, s, cx, cy), closed=True, facecolor=fc, edgecolor=ec, linewidth=0.8,
                    joinstyle="round", **kw),
            Polygon(_obrot(KAMERA_OBIEKTYW, kier, s, cx, cy), closed=True, facecolor=ec, edgecolor=ec, linewidth=0.8,
                    joinstyle="round", **kw)]


def art_pir(cx, cy, kier, s, fc, ec, **kw):
    """Czujka PIR: podstawa przy scianie i kopulka z soczewka skierowana w strone kier."""
    bx, by = _obrot([(-0.2, 0.0)], kier, s, cx, cy)[0]
    return [Polygon(_obrot(PIR_PODSTAWA, kier, s, cx, cy), closed=True, facecolor=ec, edgecolor=ec, linewidth=0.6,
                    **kw),
            Wedge((bx, by), 0.5 * s, kier - 90, kier + 90, facecolor=fc, edgecolor=ec, linewidth=0.8, **kw),
            Wedge((bx, by), 0.27 * s, kier - 90, kier + 90, facecolor="none", edgecolor=ec, linewidth=0.5, **kw)]


def art_oczko(cx, cy, r, **kw):
    """Oczko wpuszczane w sufit podwieszany."""
    return [Circle((cx, cy), r, facecolor="#ffe14d", edgecolor="#8a6d00", linewidth=0.7, **kw),
            Circle((cx, cy), r * 0.38, facecolor="#fffbe0", edgecolor="none", **kw)]


def art_lampa(cx, cy, r, **kw):
    """Lampa wiszaca: symbol punktu swietlnego (kolko z krzyzykiem)."""
    d = r * 0.62
    return [Circle((cx, cy), r, facecolor="white", edgecolor="#d62828", linewidth=1.1, **kw),
            Line2D([cx - d, cx + d], [cy - d, cy + d], color="#d62828", lw=1.0, **kw),
            Line2D([cx - d, cx + d], [cy + d, cy - d], color="#d62828", lw=1.0, **kw)]


def art_kinkiet(cx, cy, r, **kw):
    """Kinkiet: polkole przy scianie (sciana ponizej punktu)."""
    return [Wedge((cx, cy), r, 0, 180, facecolor="#ffd60a", edgecolor="#9a7d00", linewidth=0.8, **kw)]


def dodaj(ax, artysci):
    for a in artysci:
        if isinstance(a, Line2D):
            ax.add_line(a)
        else:
            ax.add_patch(a)


def kamera(ax, xy, kier, s=0.30, fc="#d62828", ec="#5c0a0a", z=12):
    """Kamera skierowana w strone kier (stopnie, 0 = w prawo, przeciwnie do ruchu wskazowek zegara)."""
    dodaj(ax, art_kamera(*P(*xy), kier, s, fc, ec, zorder=z))


def pir(ax, xy, kier, s=0.24, fc="#f08c2e", ec="#7a3d00", z=12):
    dodaj(ax, art_pir(*P(*xy), kier, s, fc, ec, zorder=z))


def oczko(ax, xy, z=11):
    dodaj(ax, art_oczko(*P(*xy), 3.4 * S, zorder=z))


def lampa(ax, xy, z=11):
    dodaj(ax, art_lampa(*P(*xy), 5.5 * S, zorder=z))


def kinkiet(ax, xy, z=11):
    dodaj(ax, art_kinkiet(*P(*xy), 6 * S, zorder=z))


class Ikona:
    """Uchwyt legendy rysujacy ikone (kamera, pir, oczko, lampa, kinkiet)."""

    def __init__(self, rodzaj, fc=None, ec=None):
        self.rodzaj, self.fc, self.ec = rodzaj, fc, ec


class IkonaHandler(HandlerBase):
    def create_artists(self, legend, orig, xdescent, ydescent, width, height, fontsize, trans):
        cx, cy = width / 2 - xdescent, height / 2 - ydescent
        if orig.rodzaj == "kamera":
            return art_kamera(cx, cy, 0, height * 1.75, orig.fc, orig.ec, transform=trans)
        if orig.rodzaj == "pir":
            return art_pir(cx + height * 0.2, cy, 0, height * 1.6, orig.fc, orig.ec, transform=trans)
        if orig.rodzaj == "oczko":
            return art_oczko(cx, cy, height * 0.62, transform=trans)
        if orig.rodzaj == "lampa":
            return art_lampa(cx, cy, height * 0.85, transform=trans)
        if orig.rodzaj == "kinkiet":
            return art_kinkiet(cx, cy - height * 0.35, height * 0.9, transform=trans)
        return []


def legenda(ax, pozycje, ncol=3, fontsize=7.8):
    """pozycje: lista (uchwyt, etykieta); uchwyt Ikona rysuje ikone zamiast znacznika."""
    return ax.legend([p[0] for p in pozycje], [p[1] for p in pozycje], handler_map={Ikona: IkonaHandler()},
                     loc="upper left", bbox_to_anchor=(0.0, -0.01), ncol=ncol, fontsize=fontsize, frameon=False)


KOLOR_WYMIARU = {"sciana": "#1f4fd8", "otwor": "#1c8a3a", "uzytkownik": "#b00020"}


def wymiar(ax, d, size=6.0, z=9):
    """Wymiar z planu PDF: linia wymiarowa ze strzalkami, linie pomocnicze od krawedzi sciany, wartosc w cm."""
    kolor = KOLOR_WYMIARU[d["rodzaj"]]
    for e, p in ((d["e1"], d["p1"]), (d["e2"], d["p2"])):
        (ex, ey), (px, py) = P(*e), P(*p)
        dl = math.hypot(px - ex, py - ey)
        if dl > 1e-9:
            ux, uy = (px - ex) / dl, (py - ey) / dl
            ax.plot([ex, px + ux * 1.5 * S], [ey, py + uy * 1.5 * S], color=kolor, lw=0.4, alpha=0.75, zorder=z)
    (x1, y1), (x2, y2) = P(*d["p1"]), P(*d["p2"])
    ax.annotate("", xy=(x2, y2), xytext=(x1, y1), zorder=z,
                arrowprops=dict(arrowstyle="<|-|>,head_length=0.5,head_width=0.18", color=kolor, lw=0.55,
                                shrinkA=0, shrinkB=0, mutation_scale=6))
    tx, ty = P(*d["t"])
    ax.text(tx, ty, d["tekst"], ha="center", va="center", fontsize=size, color=kolor, rotation=-d["rot"],
            rotation_mode="anchor", zorder=z + 0.5,
            bbox=dict(boxstyle="round,pad=0.12,rounding_size=0.25", facecolor="white", edgecolor="none", alpha=0.9))


# Czujniki temperatury i wilgotnosci Aqara (lazienka i schowek - polozenie orientacyjne)
TEMP = [(560, 585), (345, 341), (180, 445), (342, 611), (850, 228), (508, 336)]


def czujnik_temp(ax, xy, z=12):
    x, y = P(*xy)
    ax.plot(x, y, marker="o", markersize=9, markerfacecolor="white", markeredgecolor="#c0392b", markeredgewidth=1.2,
            linestyle="none", zorder=z)
    ax.text(x, y, "T", ha="center", va="center", fontsize=5.5, color="#c0392b", fontweight="bold", zorder=z + 1)


def _nic(*args, **kwargs):
    return None


def draw_base(ax, alpha=1.0, opisy=True):
    """Sciany, podlogi, okna, drzwi, meble. alpha < 1 wycisza meble pod warstwy z urzadzeniami;
    opisy=False pomija podpisy mebli i stref (zostaja nazwy pomieszczen)."""
    lab = label if opisy else _nic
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
    # Drzwi wewnętrzne: prawe, otwierane na stronę salonu; wejściowe: na zewnątrz (na korytarz kamienicy)
    door(ax, (650, 232), (590, 232), 90, ccw=False)         # wejsciowe
    door(ax, (398, 362), (398, 418), 90, ccw=True)          # pokoj Romka
    door(ax, (700, 343), (700, 287), 90, ccw=True)          # lazienka
    door(ax, (485, 358), (432, 358), 90, ccw=True)          # schowek
    door(ax, (416.4, 443.6), (459.2, 487.1), 90, ccw=True)  # biuro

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
    lab(ax, (256, 268), "łóżko", size=6.5)
    wardrobe(ax, 318, 247, 362, 338, a, opis=opisy)
    rect(ax, 112, 247, 148, 428, facecolor=WOOD, edgecolor=WOOD_EDGE, linewidth=0.9, alpha=a)
    lab(ax, (130, 300), "biureczko", size=6.5, rot=90)
    chair(ax, 162, 340, a)

    # Sypialnia (lozko z zaglowkiem z wbudowanymi poleczkami)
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

    # Biuro
    wardrobe(ax, 278, 437, 365, 472, a, opis=opisy)
    rect(ax, 272, 602, 412, 643, facecolor=WOOD, edgecolor=WOOD_EDGE, linewidth=0.9, alpha=a)
    lab(ax, (342, 631), "biurko (2 stanowiska)", size=6.3)
    chair(ax, 302, 589, a, s=9)
    chair(ax, 374, 589, a, s=9)
    rect(ax, 421, 520, 447, 604, facecolor=WOOD, edgecolor=WOOD_EDGE, linewidth=0.9, alpha=a)
    for yy in range(534, 604, 14):
        line(ax, (421, yy), (447, yy), color=WOOD_EDGE, lw=0.5, alpha=a)
    lab(ax, (434, 562), "regał", size=6, rot=90)
    rect(ax, 412, 606, 447, 643, facecolor=WOOD, edgecolor=WOOD_EDGE, linewidth=0.9, alpha=a)

    # Lazienka (rozklad ze szkicu Przemka): stelaz WC z miska, dwie szafki, umywalka, prysznic walk-in, grzejnik
    L = DANE["lazienka"]
    sanit = dict(facecolor="white", edgecolor="#8a8a8a", linewidth=0.8, alpha=a)
    st = L["stelaz"]
    rect(ax, *st, **sanit)
    lab(ax, ((st[0] + st[2]) / 2, (st[1] + st[3]) / 2), "stelaż WC", size=4.6)
    for sz in L["szafki"]:
        rect(ax, *sz, **sanit)
        lab(ax, ((sz[0] + sz[2]) / 2, (sz[1] + sz[3]) / 2), "szafka", size=5)
    wc = L["wc"]
    ax.add_patch(Ellipse(P(wc["cx"], wc["cy"]), 2 * wc["rx"] * S, 2 * wc["ry"] * S, zorder=3, **sanit))
    lab(ax, (wc["cx"], wc["cy"]), "WC", size=5)
    u = L["umywalka"]
    rect(ax, *u, **sanit)
    ax.add_patch(Ellipse(P((u[0] + u[2]) / 2, (u[1] + u[3]) / 2 + 1), (u[2] - u[0] - 10) * S, (u[3] - u[1] - 7) * S,
                         facecolor="#dfe9f3", edgecolor="#a9bccd", linewidth=0.6, zorder=3.1, alpha=a))
    lab(ax, ((u[0] + u[2]) / 2, u[1] - 6), "umywalka", size=5)
    line(ax, *L["prysznic"]["szklo"], color=GLASS, lw=2.2, z=4)
    lab(ax, L["prysznic"]["etykieta"], "prysznic\nwalk-in", size=5.5)
    g = L["grzejnik"]
    rect(ax, *g, facecolor="#f7c6dc", edgecolor="#d63384", linewidth=0.9, z=3.2)
    lab(ax, ((g[0] + g[2]) / 2, g[1] - 6), "grzejnik", size=5, color="#a4245f")

    # Schowek: pralka w lewym rogu tuz za drzwiami
    rect(ax, 399, 317, 431, 351, **sanit)
    ax.add_patch(Circle(P(415, 334), 10 * S, facecolor="#dfe9f3", edgecolor="#8a8a8a", linewidth=0.6, zorder=3.1,
                        alpha=a))
    lab(ax, (415, 311), "pralka", size=5.5)

    # Salon: RTV, naroznik, stol, przedpokoj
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

    wardrobe(ax, 532, 265, 570, 355, a, opis=opisy)
    ac_unit(ax, text="klimatyzator" if opisy else None)

    # Aneks kuchenny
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
    cxk, cyk = P(931, 489.5)
    w, h = 30 * S, 27 * S
    rotated(ax, Rectangle((cxk - w / 2, cyk - h / 2), w, h, facecolor="#272727", edgecolor="#b59400", linewidth=0.9,
                          zorder=3.5, alpha=a), (931, 489.5), ang)
    for ox, oy, r in [(-0.12, 0.1, 0.075), (0.12, 0.1, 0.06), (-0.12, -0.1, 0.06), (0.12, -0.1, 0.075)]:
        c = matplotlib.patches.Circle((cxk + ox, cyk + oy), r, facecolor="none", edgecolor="#8a8a8a", linewidth=0.7,
                                      zorder=3.7, alpha=a)
        rotated(ax, c, (931, 489.5), ang)
    lab(ax, (888, 386), "zlew", size=6, color="#3f6d8c")
    lab(ax, (896, 490), "płyta", size=6, color="#7a6400")
    lab(ax, (935, 440), "zabudowa kuchenna", size=6, rot=-82)

    # Etykiety pomieszczen i stref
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
# Czujki PIR alarmu: pokrycie ok. 110-120 stopni (rysujemy 115), zasieg orientacyjny.
# (pozycja, kierunek, pomieszczenie, zasieg w m, przesuniecie etykiety w m)
PIR_KAT = 115
PIRY = [((796, 552), 125, "salon", 9.0, (-0.6, 0.3)), ((370, 424), 140, "dziecko", 6.0, (0.55, 0.25)),
        ((381, 458), 253, "biuro", 6.0, (-0.55, -0.32))]
for (xy, face, room, rng, off) in PIRY:
    x, y = P(*xy)
    pw = Wedge((x, y), rng, face - PIR_KAT / 2, face + PIR_KAT / 2, facecolor="#f4a261", alpha=0.12, edgecolor="none",
               zorder=2.9)
    ax.add_patch(pw)
    pw.set_clip_path(rooms[room])
    pir(ax, xy, face)
    tag(ax, xy, "PIR", off[0], off[1], color="#b05a12")
kamera(ax, (808, 567), 118)
tag(ax, (808, 567), "Reolink 180° (280 cm)", 1.15, 0.5, color="#9d0208")
kamera(ax, (128, 420), 36, s=0.24, fc="#c3ccd4", ec="#56636f")
tag(ax, (128, 420), "Tapo (mikrofon: polecenia)", 0.95, 0.45, color="#56636f")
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
    czujnik_temp(ax, xy)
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
    kinkiet(ax, (xy[0], 643))
tag(ax, (341, 641), "kinkiety Hue", 0.0, -0.42, color="#7a6400")
for xy, txt, off in [((922, 425), "zalanie (zmywarka)", (-1.3, 0.2)), ((415, 334), "zalanie (pralka)", (-0.8, 1.05))]:
    mark(ax, xy, "v", 8, "#1e88e5")
    tag(ax, xy, txt, off[0], off[1], color="#1565c0")
mark(ax, (788, 612), "p", 9, "#e0e0e0", ec="#424242")
tag(ax, (788, 612), "czujnik dymu", -0.2, -1.5, color="#424242")
mark(ax, (860, 291), "s", 6.5, "white", ec="#d63384", lw=1.2)
tag(ax, (860, 291), "gniazdko Aqara (grzałka)", 0.55, -0.62, color="#a4245f")
label(ax, (462, 341), "QNAP · PLC · Kincony\nrouter · switche", size=5.6, color="#555555")

legenda(ax, [
    (Ikona("kamera", "#d62828", "#5c0a0a"), "kamera Reolink 180° (pod sufitem)"),
    (Patch(facecolor="#ff5a5f", alpha=0.25), "pole widzenia Reolinka (orientacyjnie)"),
    (Ikona("pir", "#f08c2e", "#7a3d00"), "czujka ruchu PIR alarmu (pod sufitem)"),
    (Patch(facecolor="#f4a261", alpha=0.3), "zasięg PIR: ok. 110–120° (orientacyjnie; szkło blokuje podczerwień)"),
    (Ikona("kamera", "#c3ccd4", "#56636f"), "kamera Tapo (dla Alfreda tylko mikrofon)"),
    (Line2D([], [], marker="s", color="none", markerfacecolor="#7b2cbf", markeredgecolor="white", markersize=7),
     "kontaktron (wejście, łazienka, balkon)"),
    (Line2D([], [], marker="o", color="none", markerfacecolor="white", markeredgecolor="#c0392b", markersize=8),
     "czujnik temp./wilg. Aqara"),
    (Line2D([], [], marker="s", color="none", markerfacecolor="#2e7d32", markeredgecolor="black", markersize=8),
     "tablet Xiaomi Pad 7 (planowany)"),
    (Line2D([], [], marker="o", color="none", markerfacecolor="#3cc1e6", markeredgecolor="black", markersize=8),
     "Amazon Echo (RTV, sypialnia; co najwyżej głośnik)"),
    (Line2D([], [], marker="s", color="none", markerfacecolor="#ffb703", markeredgecolor="black", markersize=7),
     "Ulanzi TC001"),
    (Line2D([], [], marker="s", color="none", markerfacecolor="#4a4a4a", markeredgecolor="white", markersize=7),
     "E-ink E1001 (przy wejściu), E1002 (biuro)"),
    (Line2D([], [], marker="s", color="none", markerfacecolor="#34495e", markeredgecolor="white", markersize=7),
     "Dell Wyse J4105"),
    (Ikona("kinkiet"), "kinkiety Philips Hue"),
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

# 3) Propozycja mmWave na nowym podkladzie
fig, ax = new_fig()
rooms = draw_base(ax, alpha=0.5)
w = Wedge((rx, ry), 8.5, 28, 208, facecolor="#ff6b6b", alpha=0.10, edgecolor="none", zorder=2.8)
ax.add_patch(w)
w.set_clip_path(rooms["salon"])
kamera(ax, (808, 567), 118)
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
legenda(ax, [
    (Ikona("kamera", "#d62828", "#5c0a0a"), "kamera Reolink 180°"),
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

# 4) Propozycja wezlow audio (mikrofony i glosniki Alfreda)
fig, ax = new_fig()
rooms = draw_base(ax, alpha=0.5)
NODE = "#1f6feb"
# Lazienka bez mikrofonow; pokoj Romka: mikrofon kamery Tapo tylko do polecen (bez ciaglej transkrypcji)
h = Polygon(pts(ROOMS["lazienka"]), closed=True, facecolor="none", edgecolor="#8a8a8a", hatch="xx", linewidth=0,
            alpha=0.55, zorder=3.7)
ax.add_patch(h)
h = Polygon(pts(ROOMS["dziecko"]), closed=True, facecolor="none", edgecolor="#9aa5b1", hatch="//", linewidth=0,
            alpha=0.5, zorder=3.7)
ax.add_patch(h)
label(ax, (250, 400), "tylko polecenia (mikrofon Tapo)", size=7, color="#56636f", style="italic")
label(ax, (762, 300), "bez mikrofonów", size=7, color="#6b6b6b", style="italic")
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
# Mikrofony kamer: A7 Reolink (salon, pomocniczo), A8 Tapo (pokoj Romka, tylko polecenia)
for code, xy, kier, rng, room, off in [("A7", (808, 567), 118, 4.0, "salon", (0.55, -0.35)),
                                       ("A8", (128, 420), 36, 3.5, "dziecko", (0.5, 0.42))]:
    c = P(*xy)
    for fc, ec, a in ((NODE, "none", 0.10), ("none", NODE, 0.6)):
        circ = matplotlib.patches.Circle(c, rng, facecolor=fc, edgecolor=ec, linewidth=0.9, alpha=a, zorder=3.8,
                                         linestyle=(0, (4, 2)))
        ax.add_patch(circ)
        circ.set_clip_path(rooms[room])
    kamera(ax, xy, kier, s=0.26, fc=NODE, ec="#0b3a8f")
    ax.text(c[0] + off[0], c[1] + off[1], code, ha="center", va="center", fontsize=9, fontweight="bold", color=NODE,
            zorder=12, bbox=dict(boxstyle="round,pad=0.15", facecolor="white", edgecolor="none", alpha=0.85))
# Odleglosci od srodka stolu: dlaczego jeden mikrofon nie wystarczy na cala strefe otwarta
for (tx, ty), txt, t, (lx, ly) in [((931, 489.5), "≈ 3,0 m", 0.5, (0.0, 0.18)),
                                   ((916.5, 383.5), "≈ 3,9 m", 0.4, (-0.34, 0.0)),
                                   ((494, 577), "≈ 4,8 m", 0.5, (0.0, 0.18))]:
    (x1, y1), (x2, y2) = P(771, 560), P(tx, ty)
    ax.plot([x1, x2], [y1, y2], color="#555555", lw=0.9, ls=(0, (2, 2)), zorder=10)
    ax.text(x1 + (x2 - x1) * t + lx, y1 + (y2 - y1) * t + ly, txt, ha="center", va="center", fontsize=7.5,
            color="#333333", zorder=12, path_effects=HALO)
legenda(ax, [
    (Line2D([], [], marker="o", color="none", markerfacecolor=NODE, markeredgecolor="white", markersize=10),
     "mikrofon konferencyjny Jabra Speak2 40"),
    (Line2D([], [], marker="H", color="none", markerfacecolor=NODE, markeredgecolor="white", markersize=11),
     "ReSpeaker XVF3800 z sygnałem z Denona"),
    (Line2D([], [], marker="D", color="none", markerfacecolor=NODE, markeredgecolor="white", markersize=8),
     "satelita Home Assistant Voice"),
    (Line2D([], [], marker="s", color="none", markerfacecolor=NODE, markeredgecolor="white", markersize=9),
     "tablet przy wejściu (planowany)"),
    (Ikona("kamera", NODE, "#0b3a8f"), "mikrofon kamery: A7 Reolink (pomocniczo), A8 Tapo (tylko polecenia)"),
    (Line2D([], [], marker="o", color="none", markerfacecolor="#b0bec5", markeredgecolor="#546e7a", markersize=7),
     "Amazon Echo — co najwyżej głośnik"),
    (Patch(facecolor=NODE, alpha=0.25), "zasięg węzła (orientacyjnie)"),
    (Patch(facecolor="none", edgecolor="#8a8a8a", hatch="xx"), "bez mikrofonów (łazienka)"),
    (Patch(facecolor="none", edgecolor="#9aa5b1", hatch="//"), "tylko polecenia, bez ciągłej transkrypcji"),
    (Line2D([], [], color="#555555", lw=0.9, ls=(0, (2, 2))), "odległość od środka stołu"),
], fontsize=8)
ax.text(0.0, -0.145,
        "A1 tablet przy wejściu · A2 stół: Jabra Speak2 40 + Raspberry Pi Zero 2 W pod blatem · A3 biuro: Jabra Speak2 40 "
        "na biurku + Dell Wyse na półce · A4 aneks i A6 sypialnia (półka w zagłówku): Home Assistant Voice\n"
        "A5 szafka RTV: ReSpeaker XVF3800 + Brix z sygnałem wzorcowym z Denona · A7, A8: mikrofony kamer (strumień RTSP; "
        "odpowiedź gra najbliższy głośnik albo zegarek). Ciągły nasłuch: salon, biuro, sypialnia.\n"
        "Zasięgi orientacyjne: Jabra do 2,3 m (dane producenta), XVF3800 do 5 m, pozostałe ok. 3–4 m. Echo: co najwyżej "
        "głośnik. Uzasadnienie i ceny: docs/mikrofony.md.",
        transform=ax.transAxes, fontsize=7.6, color="#555555", va="top", ha="left")
finish(ax, "Propozycja węzłów audio Alfreda", SUB)
fig.savefig(OUT / "schemat_audio.png", bbox_inches="tight", facecolor="white")
plt.close(fig)
# 5) Wymiary z planu PDF
fig, ax = new_fig()
draw_base(ax, alpha=0.22, opisy=False)
for d in DANE["wymiary"]:
    wymiar(ax, d)
legenda(ax, [
    (Line2D([], [], color=KOLOR_WYMIARU["sciana"], lw=1.2), "wymiar ściany (cm)"),
    (Line2D([], [], color=KOLOR_WYMIARU["otwor"], lw=1.2), "wymiar otworu: okno, drzwi (cm)"),
    (Line2D([], [], color=KOLOR_WYMIARU["uzytkownik"], lw=1.2),
     "270 cm — od ściany z oknem do szklanej ścianki (dopisane przez Przemka)"),
    (Line2D([], [], color=GLASS, lw=3), "szklana ścianka z drzwiami przesuwnymi"),
], fontsize=8)
ax.text(0.0, -0.075, "Liczby przepisane z planu PDF (str. 1; kolory jak w oryginale). Rysunek jest przerysowany z "
        "dokładnością ok. 2–6 cm, więc wymiarem jest liczba, nie długość odcinka na rysunku.",
        transform=ax.transAxes, fontsize=7.6, color="#555555", va="top", ha="left")
finish(ax, "Plan mieszkania — wymiary (cm)", SUB)
fig.savefig(OUT / "plan_wymiary.png", bbox_inches="tight", facecolor="white")
plt.close(fig)

# 6) Oswietlenie: oczka, lampy wiszace, kinkiety
fig, ax = new_fig()
draw_base(ax, alpha=0.45)
NAZWY_POM = {"salon": "salon z aneksem", "dziecko": "pokój Romka", "lazienka": "łazienka", "sypialnia": "sypialnia",
             "biuro": "biuro", "schowek": "schowek"}
for lista in DANE["oczka"].values():
    for xy in lista:
        oczko(ax, xy)
for lp in DANE["lampy"]:
    lampa(ax, lp["xy"])
KINKIETY = [(305, 643), (378, 643)]
for xy in KINKIETY:
    kinkiet(ax, xy)
tag(ax, (341, 641), "kinkiety Hue", 0.0, -0.42, color="#7a6400")
n_oczek = sum(len(v) for v in DANE["oczka"].values())
legenda(ax, [
    (Ikona("oczko"), f"oczko fi60 wpuszczane w sufit ({n_oczek} szt.)"),
    (Ikona("lampa"), f"lampa wisząca ({len(DANE['lampy'])} szt.: pokój Romka, sypialnia, nad stołem)"),
    (Ikona("kinkiet"), f"kinkiet Philips Hue RGB na ścianie ({len(KINKIETY)} szt., biuro)"),
], fontsize=8)
ax.text(0.0, -0.06, "Oczka według pomieszczeń: " + " · ".join(
    f"{NAZWY_POM[k]} {len(v)}" for k, v in sorted(DANE["oczka"].items(), key=lambda kv: -len(kv[1]))) +
        ". Sterowanie obwodami: Kincony T16M ze sterownikiem PLC (schowek), kinkiety przez Philips Hue.",
        transform=ax.transAxes, fontsize=7.6, color="#555555", va="top", ha="left")
finish(ax, "Plan mieszkania — oświetlenie",
       "Sufit podwieszany z płyt g-k w całym mieszkaniu. Położenie punktów świetlnych orientacyjne (ze szkicu Przemka).")
fig.savefig(OUT / "plan_oswietlenie.png", bbox_inches="tight", facecolor="white")
plt.close(fig)

# 7) Ogrzewanie: petle podlogowki, grzejnik w lazience, klimatyzator, czujniki temperatury
fig, ax = new_fig()
rooms = draw_base(ax, alpha=0.3, opisy=False)
PETLA = {"tradycyjna": ("#e4572e", "---", "~7 cm"), "frezowana": ("#7b2cbf", "....", "~2 cm")}
for p in DANE["petle"]:
    kol, hatch, gl = PETLA[p["typ"]]
    ax.add_patch(Polygon(pts(p["poly"]), closed=True, facecolor=kol, edgecolor="none", alpha=0.13, zorder=3.6))
    ax.add_patch(Polygon(pts(p["poly"]), closed=True, facecolor="none", edgecolor=kol, hatch=hatch, linewidth=0,
                         alpha=0.45, zorder=3.7))
    ax.add_patch(Polygon(pts(p["poly"]), closed=True, facecolor="none", edgecolor=kol, linewidth=1.2,
                         linestyle=(0, (5, 2)), zorder=3.8))
    lx, ly = P(*p["etykieta"])
    ax.text(lx, ly, p["id"], ha="center", va="center", fontsize=17, fontweight="bold", color=kol, zorder=9,
            path_effects=[pe.withStroke(linewidth=3.5, foreground="white")])
    ax.text(lx, ly - 0.36, gl, ha="center", va="center", fontsize=7, color=kol, zorder=9, path_effects=HALO)
g = DANE["lazienka"]["grzejnik"]
tag(ax, ((g[0] + g[2]) / 2, g[3]), "grzejnik (CO + grzałka)", -1.25, -0.55, color="#a4245f")
mark(ax, (860, 291), "s", 6.5, "white", ec="#d63384", lw=1.2)
tag(ax, (860, 291), "gniazdko Aqara", 0.75, -0.75, color="#a4245f")
for xy in TEMP:
    czujnik_temp(ax, xy)
label(ax, (783, 634), "klimatyzator", size=6, color="#5b7c99", style="italic")
legenda(ax, [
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
ax.text(0.0, -0.1, "Kocioł Viessmann, rozdzielacz podłogówki z siłownikami i sterownik Kincony KC868-A16v3 są w kotłowni "
        "w piwnicy. Przebieg i granice pętli orientacyjne (ze szkicu Przemka).\nPętle F–H leżą ok. 2 cm pod posadzką — "
        "nie wiercić w podłodze w sypialni, biurze i pokoju Romka (progi, meble, listwy).",
        transform=ax.transAxes, fontsize=7.6, color="#555555", va="top", ha="left")
finish(ax, "Ogrzewanie — pętle podłogówki, grzejnik i klimatyzacja",
       "Pętle A–E: podłogówka tradycyjna pod jastrychem; F–H: podłogówka frezowana w wylewce samopoziomującej.")
fig.savefig(OUT / "schemat_ogrzewanie.png", bbox_inches="tight", facecolor="white")
plt.close(fig)

# Dane warstw dla planu interaktywnego (jedno zrodlo: warstwy.json)
(Path(__file__).resolve().parent / "interaktywny" / "warstwy.js").write_text(
    "// Wygenerowane przez docs/plan/generuj_plany.py z docs/plan/warstwy.json \u2014 nie edytuj r\u0119cznie.\n"
    "window.PLAN_WARSTWY = " + zwarty_json(DANE) + ";\n", encoding="utf-8")
print("ok")
