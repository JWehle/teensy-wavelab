"""Drawing helpers for the block diagram sheets: boxes, wires, badges, legend.

Every sheet is drawn on axes whose units are inches (a 17 x 11 in tabloid
page), so text sizes in points and box sizes in inches line up directly:
one line of 5.4 pt text is about 0.09 in tall.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence, Tuple, Union

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Circle, FancyArrowPatch, FancyBboxPatch, Polygon, Rectangle

PAGE_W, PAGE_H = 17.0, 11.0
FONT = "DejaVu Sans"
MONO = "DejaVu Sans Mono"

# Block colors: (fill, edge) per layer.
STYLES = {
    "gui": ("#DDEBF7", "#2E6DA4"),      # PC: Qt widgets
    "host": ("#E2F0D9", "#4E8A3A"),     # PC: Python modules and threads
    "os": ("#EDEDED", "#707070"),       # PC: operating system, drivers
    "loop": ("#FFF2CC", "#B07D00"),     # Teensy: main context (loop)
    "audio": ("#FBE3D6", "#C55A11"),    # Teensy: audio interrupt objects
    "periph": ("#E6E0EE", "#6A4C93"),   # Teensy: MCU hardware peripherals
    "ext": ("#E4E4E4", "#303030"),      # external chips and connectors
    "store": ("#DDF2EE", "#138D75"),    # files and storage
    "note": ("#FFFFFF", "#9A9A9A"),     # explanation boxes
}

# Wire kinds: (color, width, dash, description).
WIRES = {
    "audio": ("#1F4E79", 1.7, "-", "Audio samples (blocks of 64)"),
    "call": ("#6E6E6E", 0.9, "-", "Function call / settings write"),
    "cmd": ("#E67E22", 1.4, "-", "USB command packets (host → board)"),
    "evt": ("#E67E22", 1.4, (0, (3, 1.6)), "USB event packets (board → host)"),
    "midi": ("#8E44AD", 1.4, "-", "MIDI bytes / note events"),
    "file": ("#138D75", 1.3, "-", "SD card file data"),
    "i2c": ("#9A7D0A", 1.2, "-", "I2C sensor readings"),
    "irq": ("#C0392B", 1.0, (0, (1.5, 1.5)), "Interrupt / timing"),
}

TRACE_KEY = "#C0392B"     # badges 1..8: a key press becomes sound
TRACE_SLIDER = "#2E6DA4"  # badges A..H: a GUI slider reaches the sound


@dataclass
class Placed:
    """A text artist and the box it must stay inside, for the overflow check."""
    artist: object
    x: float
    y: float
    w: float
    h: float
    name: str


class Sheet:
    def __init__(self, title: str, subtitle: str):
        self.fig = plt.figure(figsize=(PAGE_W, PAGE_H))
        self.ax = self.fig.add_axes([0, 0, 1, 1])
        self.ax.set_xlim(0, PAGE_W)
        self.ax.set_ylim(0, PAGE_H)
        self.ax.axis("off")
        self.placed: List[Placed] = []
        self.ax.text(0.22, 10.78, title, fontsize=17, fontweight="bold", family=FONT,
                     va="center", color="#1A1A1A")
        self.ax.text(0.22, 10.5, subtitle, fontsize=9, family=FONT, va="center", color="#404040")
        self.ax.add_line(Line2D([0.2, 16.8], [10.38, 10.38], color="#303030", lw=1.2))

    # ----- blocks -----

    def region(self, x, y, w, h, label, style, sub: Sequence[str] = (), dashed=False,
               lsize=7.4, alpha=0.35, label_color=None):
        fill, edge = STYLES[style]
        self.ax.add_patch(FancyBboxPatch(
            (x, y), w, h, boxstyle="round,pad=0,rounding_size=0.08", fc=fill, ec=edge,
            lw=1.3, alpha=alpha, ls="--" if dashed else "-", zorder=0))
        self.ax.add_patch(FancyBboxPatch(
            (x, y), w, h, boxstyle="round,pad=0,rounding_size=0.08", fc="none", ec=edge,
            lw=1.3, ls="--" if dashed else "-", zorder=0.5))
        t = self.ax.text(x + 0.1, y + h - 0.1, label, fontsize=lsize, fontweight="bold",
                         family=FONT, va="top", color=label_color or edge, zorder=6)
        self.placed.append(Placed(t, x, y, w, h, label))
        line_y = y + h - 0.1 - lsize * 1.45 / 72
        for s in sub:
            t = self.ax.text(x + 0.1, line_y, s, fontsize=5.4, family=FONT, va="top",
                             color="#333333", zorder=6)
            self.placed.append(Placed(t, x, y, w, h, label))
            line_y -= 5.4 * 1.3 / 72

    def box(self, x, y, w, h, title, lines: Iterable = (), style="loop", tsize=6.6,
            bsize=5.3, shadow=0, dashed=False, mono_title=False, center=False, lw=1.0,
            title_color=None):
        """A block. Lines may be str, or (str, 'code' | 'cmd' | 'em' | 'dim')."""
        fill, edge = STYLES[style]
        for k in range(shadow, 0, -1):
            off = 0.055 * k
            self.ax.add_patch(FancyBboxPatch(
                (x + off, y - off), w, h, boxstyle="round,pad=0,rounding_size=0.04",
                fc=fill, ec=edge, lw=0.8, zorder=2))
        self.ax.add_patch(FancyBboxPatch(
            (x, y), w, h, boxstyle="round,pad=0,rounding_size=0.04", fc=fill, ec=edge,
            lw=lw, ls=(0, (4, 2)) if dashed else "-", zorder=3))
        tx = x + w / 2 if center else x + 0.055
        ha = "center" if center else "left"
        t = self.ax.text(tx, y + h - 0.045, title, fontsize=tsize, fontweight="bold",
                         family=MONO if mono_title else FONT, va="top", ha=ha,
                         color=title_color or "#111111", zorder=5)
        self.placed.append(Placed(t, x, y, w, h, title))
        line_y = y + h - 0.05 - tsize * 1.32 / 72
        for item in lines:
            text, kind = (item, "") if isinstance(item, str) else item
            color, family, style_ = "#222222", FONT, "normal"
            if kind == "code":
                family = MONO
            elif kind == "cmd":
                color, family = "#B35900", MONO
            elif kind == "em":
                style_ = "italic"
                color = "#444444"
            elif kind == "dim":
                color = "#666666"
            elif kind == "bold":
                pass
            if text:
                t = self.ax.text(tx, line_y, text, fontsize=bsize, family=family, va="top",
                                 ha=ha, color=color, style=style_, zorder=5,
                                 fontweight="bold" if kind == "bold" else "normal")
                self.placed.append(Placed(t, x, y, w, h, title))
            line_y -= bsize * 1.27 / 72
        return (x, y, w, h)

    def mux(self, x, y, w, h, label, lines=(), bsize=4.6):
        """A trapezoid selector: one of several sources is connected."""
        fill, edge = STYLES["audio"]
        inset = h * 0.18
        self.ax.add_patch(Polygon([(x, y), (x + w, y + inset), (x + w, y + h - inset), (x, y + h)],
                                  closed=True, fc="#FFFFFF", ec=edge, lw=1.0, zorder=3))
        t = self.ax.text(x + w / 2, y + h / 2 + 0.03, label, fontsize=5.0, fontweight="bold",
                         family=FONT, ha="center", va="bottom", rotation=90, zorder=5)
        return t

    def flag(self, x, y, text, kind="audio", point="right", size=5.0):
        """A net label: a named connection continued elsewhere."""
        color = WIRES[kind][0]
        w = len(text) * size * 0.62 / 72 + 0.12
        h = 0.15
        if point == "right":
            pts = [(x, y - h / 2), (x + w, y - h / 2), (x + w + 0.08, y), (x + w, y + h / 2),
                   (x, y + h / 2)]
            tx = x + w / 2
        else:
            pts = [(x, y - h / 2), (x - w, y - h / 2), (x - w - 0.08, y), (x - w, y + h / 2),
                   (x, y + h / 2)]
            tx = x - w / 2
        self.ax.add_patch(Polygon(pts, closed=True, fc="#FFFFFF", ec=color, lw=1.0, zorder=7))
        self.ax.text(tx, y, text, fontsize=size, family=FONT, fontweight="bold", color=color,
                     ha="center", va="center", zorder=8)

    # ----- wires -----

    def wire(self, pts: Sequence[Tuple[float, float]], kind="call", label=None, lpos=None,
             lsize=4.9, arrow="end", lw=None, lrot=0, lcolor=None, zorder=4, lha="center"):
        color, width, dash, _ = WIRES[kind]
        width = lw or width
        xs, ys = zip(*pts)
        self.ax.add_line(Line2D(xs, ys, color=color, lw=width, ls=dash, zorder=zorder,
                                solid_capstyle="butt"))
        head = dict(arrowstyle="-|>", mutation_scale=6 + width * 2.2, color=color, lw=0,
                    shrinkA=0, shrinkB=0, zorder=zorder + 0.1)
        if arrow in ("end", "both"):
            a, b = self._head(pts[-2], pts[-1])
            self.ax.add_patch(FancyArrowPatch(a, b, **head))
        if arrow in ("start", "both"):
            a, b = self._head(pts[1], pts[0])
            self.ax.add_patch(FancyArrowPatch(a, b, **head))
        if label:
            lx, ly = lpos if lpos else ((pts[0][0] + pts[1][0]) / 2, (pts[0][1] + pts[1][1]) / 2)
            self.ax.text(lx, ly, label, fontsize=lsize, family=FONT, color=lcolor or color,
                         ha=lha, va="center", rotation=lrot, zorder=9,
                         bbox=dict(fc="white", ec="none", pad=0.6, alpha=0.92))

    @staticmethod
    def _head(a, b):
        """A short segment ending at b, for the arrowhead, so long lines stay crisp."""
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = max((dx * dx + dy * dy) ** 0.5, 1e-6)
        k = min(0.09, length) / length
        return (b[0] - dx * k, b[1] - dy * k), b

    def dot(self, x, y, kind="call"):
        self.ax.add_patch(Circle((x, y), 0.028, color=WIRES[kind][0], zorder=6))

    def badge(self, x, y, text, color=TRACE_KEY, r=0.085):
        self.ax.add_patch(Circle((x, y), r, fc=color, ec="white", lw=0.8, zorder=12))
        self.ax.text(x, y - 0.004, text, fontsize=5.6, fontweight="bold", color="white",
                     ha="center", va="center", family=FONT, zorder=13)

    def text(self, x, y, s, size=5.4, **kw):
        kw.setdefault("family", FONT)
        kw.setdefault("va", "top")
        kw.setdefault("color", "#222222")
        kw.setdefault("zorder", 9)
        return self.ax.text(x, y, s, fontsize=size, **kw)

    # ----- footer -----

    def legend(self, x, y, w, h, wire_kinds=None, block_styles=None):
        self.ax.add_patch(Rectangle((x, y), w, h, fc="white", ec="#303030", lw=0.9, zorder=1))
        self.ax.text(x + 0.08, y + h - 0.07, "LEGEND", fontsize=6.4, fontweight="bold",
                     family=FONT, va="top")
        kinds = wire_kinds or list(WIRES)
        col_w = 2.05
        for i, kind in enumerate(kinds):
            color, width, dash, desc = WIRES[kind]
            cx = x + 0.1 + (i // 4) * col_w
            cy = y + h - 0.3 - (i % 4) * 0.155
            self.ax.add_line(Line2D([cx, cx + 0.35], [cy, cy], color=color, lw=width, ls=dash))
            a, b = self._head((cx, cy), (cx + 0.38, cy))
            self.ax.add_patch(FancyArrowPatch(a, b, arrowstyle="-|>", mutation_scale=6 + width * 2.2,
                                              color=color, lw=0, shrinkA=0, shrinkB=0))
            self.ax.text(cx + 0.45, cy, desc, fontsize=5.4, family=FONT, va="center")
        styles = block_styles or ["gui", "host", "os", "loop", "audio", "periph", "ext", "store"]
        names = {"gui": "PC: GUI widgets (Qt)", "host": "PC: Python modules / threads",
                 "os": "PC: OS driver", "loop": "Teensy: main loop() context",
                 "audio": "Teensy: audio interrupt", "periph": "Teensy: chip peripheral (hardware)",
                 "ext": "External hardware", "store": "Files / storage",
                 "note": "Explanation"}
        bx = x + 0.1 + ((len(kinds) + 3) // 4) * col_w
        for i, s in enumerate(styles):
            fill, edge = STYLES[s]
            cx = bx + (i // 4) * 1.85
            cy = y + h - 0.3 - (i % 4) * 0.155
            self.ax.add_patch(FancyBboxPatch((cx, cy - 0.05), 0.3, 0.1,
                                             boxstyle="round,pad=0,rounding_size=0.02",
                                             fc=fill, ec=edge, lw=0.9))
            self.ax.text(cx + 0.38, cy, names[s], fontsize=5.4, family=FONT, va="center")

    def title_block(self, x, y, w, h, sheet, sheets, name, revision):
        ax = self.ax
        ax.add_patch(Rectangle((x, y), w, h, fc="white", ec="#303030", lw=1.2, zorder=1))
        ax.add_line(Line2D([x, x + w], [y + h * 0.55, y + h * 0.55], color="#303030", lw=0.8))
        ax.add_line(Line2D([x + w * 0.68, x + w * 0.68], [y, y + h * 0.55], color="#303030", lw=0.8))
        ax.text(x + 0.08, y + h - 0.08, "TEENSY SYNTH LAB", fontsize=9.5, fontweight="bold",
                family=FONT, va="top")
        ax.text(x + 0.08, y + h - 0.3, name, fontsize=6.6, family=FONT, va="top")
        ax.text(x + 0.08, y + h * 0.55 - 0.07, revision, fontsize=5.4, family=FONT, va="top",
                color="#333333", linespacing=1.35)
        ax.text(x + w * 0.84, y + h * 0.55 - 0.07, "SHEET", fontsize=5.2, family=FONT,
                va="top", ha="center", color="#555555")
        ax.text(x + w * 0.84, y + 0.06, f"{sheet} / {sheets}", fontsize=12, fontweight="bold",
                family=FONT, va="bottom", ha="center")

    # ----- output -----

    def check_overflow(self) -> List[str]:
        """Names of boxes whose text spills over their edges."""
        self.fig.canvas.draw()
        renderer = self.fig.canvas.get_renderer()
        inverse = self.ax.transData.inverted()
        problems = []
        for p in self.placed:
            bb = p.artist.get_window_extent(renderer)
            (x0, y0), (x1, y1) = inverse.transform([(bb.x0, bb.y0), (bb.x1, bb.y1)])
            if x0 < p.x - 0.005 or x1 > p.x + p.w + 0.005 or y0 < p.y - 0.005:
                problems.append(f"{p.name!r}: text {p.artist.get_text()!r} spills "
                                f"(right {x1 - (p.x + p.w):+.3f}, bottom {p.y - y0:+.3f})")
        return problems
