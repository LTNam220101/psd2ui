"""Deterministic first layout (layout/llm/round_0.md) generated from the manifest, so the agent/model starts from a
page that already passes the checks instead of copying hundreds of numbers by hand.

- flow layout: every container (stage, PSD group, popup content, scroll box) splits its children into flow and
  overlay. Children that overlap a sibling (a badge over a card, a decoration over content, a label over its button
  art) are overlays: `position: absolute` relative to that container. The rest is laid out by recursive XY-cut: a
  flex column when they separate along y, else a flex row along x, else rows of rows (wrapper divs); gaps become
  `gap` when equal, else margins; cross-axis offsets become margins or `align-items` / `align-self` when centred;
  the container's `padding` is the inset of its flow content. Every box keeps its PSD size, so positions are exact.
- a decor image or a CSS box (flat / gradient panel) that is exactly its group's box and the bottom-most child becomes
  the group's background (a CSS box's border as an inset shadow); a CSS stage background (flat colour / gradient)
  goes on `.stage`
- images: content (`<img>`, `object-fit: contain`: data fields, list items, split cuts, item-like names) or decor
  (CSS background: frames, panels, ornaments, large artwork, button art under a label); mapping `images` overrides
- scroll: mapping `scroll` containers get their PSD-visible size and `overflow-*: auto` with their content in flow;
  scrollbar art drawn in the PSD is left out (the project styles the scrollbar)
- text: the CSS line box is computed back from the PSD ink box with the font's real metrics (ascent/descent and
  glyph bounds of the actual characters), so it lands where Photoshop drew it; rotated / skewed text is placed at its
  unrotated ink box and gets the PSD transform as CSS `matrix()` around the ink centre
- mapping.json: data-field / data-list / data-anim, plus the animation CSS of the motion presets
What is left to the agent: semantic names, buttons/links, grid where it reads better.
"""

from __future__ import annotations

import re

from . import fonts, motion
from . import psd as P

TOL = 0.05  # px: offsets below this are "aligned" (half a pixel off would resample every image it moves)
FLOW_TOL = 4.0  # px two neighbours' boxes may overlap (glows, shadows) and still be laid out one after the other


def text_runs(n: dict, font_table: dict) -> list[dict] | None:
    """Styled runs of a single-line text (e.g. 'X' at 32 px + '50' at 51 px) with resolved fonts, or None when the
    text has one style, several lines, or runs that do not add up to the content."""
    runs = n.get("runs") or []
    if len(runs) < 2 or "\n" in n["content"]:
        return None
    if "".join(r["text"] for r in runs).strip() != n["content"].strip():
        return None
    upper = n["css"].get("text-transform") == "uppercase"
    out = []
    for r in runs:
        face, found = fonts.lookup(font_table, r["font_postscript"])
        out.append({"text": r["text"].rstrip("\n").upper() if upper else r["text"].rstrip("\n"), "size": r["size"],
                    "color": r["color"], "family": face["family"], "weight": face["weight"],
                    "file": face.get("file") if found else None})
    return out


def ink_metrics(n: dict, font_table: dict, line: str | None = None, strut: bool = True) -> dict | None:
    """fonts.runs_metrics for a text node's first (or given) line, runs-aware. strut: include the element's own
    font as an empty run (it takes part in the CSS line box but not in a DOM text range)."""
    c = n["css"]
    size = float(c["font-size"].rstrip("px"))
    ls = float(c["letter-spacing"].rstrip("em")) * size if c.get("letter-spacing") else 0.0
    face, found = fonts.lookup(font_table, n["font_postscript"])
    main_file = face.get("file") if found else None
    runs = text_runs(n, font_table) if line is None else None
    if runs:
        if any(not r["file"] for r in runs):
            return None
        segs = [(r["file"], r["text"], r["size"], ls) for r in runs]
        if strut and main_file:
            segs.append((main_file, "", size, ls))
        return fonts.runs_metrics(segs)
    if not main_file:
        return None
    if line is None:
        content = n["content"].upper() if c.get("text-transform") == "uppercase" else n["content"]
        line = next((ln for ln in content.split("\n") if ln.strip()), "")
    return fonts.runs_metrics([(main_file, line, size, ls)]) if line.strip() else None


def line_box(n: dict, font_table: dict) -> tuple[list[float], dict]:
    """(CSS line box [x, y, w, h], extra css) of a manifest text node, computed back from the PSD ink box with the
    font metrics: baseline = line top + (line-height + max(ascent - descent)) / 2, ink top = baseline - highest
    glyph. Rotated / skewed text: the unrotated ink box (transform.box), before its CSS transform. Shared by the
    draft and the check."""
    c = n["css"]
    size = float(c["font-size"].rstrip("px"))
    lh = float(c["line-height"].rstrip("px"))
    content = n["content"].upper() if c.get("text-transform") == "uppercase" else n["content"]
    lines = content.split("\n")
    ix, iy, iw, ih = n["transform"]["box"] if n.get("transform") else n["box"]
    align = c.get("text-align", "left")
    if text_runs(n, font_table):
        mets = [ink_metrics(n, font_table)]
    else:
        mets = [ink_metrics(n, font_table, ln) if ln.strip() else None for ln in lines]
    first = next((m for m in mets if m), None)
    if first is None:  # no font file: centre the line box on the ink box
        h = lh * len(lines)
        return [ix, iy + ih / 2 - h / 2, iw + size * 0.3, h], {"white-space": "pre"}
    top = iy - ((lh + first["adm"]) / 2 - first["ink_top"])
    width = max((m["advance"] for m in mets if m), default=iw)
    if width > iw * 1.15 and ih > lh * 1.5:  # paragraph text wrapped by its PSD text box: wrap at the ink width
        rows = max(len(lines), round((ih + lh - size) / lh))
        return [ix - first["ink_left"], top, iw + size * 0.5, lh * rows], {"white-space": "pre-line"}
    m0 = mets[0] or first
    if align == "center":
        left = ix + iw / 2 - ((width - m0["advance"]) / 2 + (m0["ink_left"] + m0["ink_right"]) / 2)
    elif align == "right":
        left = ix + iw - (width - m0["advance"] + m0["ink_right"])
    else:
        left = ix - min(m["ink_left"] for m in mets if m)
    return [left, top, width + 2, lh * len(lines)], {"white-space": "pre"}


def _px(v: float) -> str:
    return f"{round(v, 2):g}px"


# ---------------------------------------------------------------------------------------------- flow geometry

def _cut_tol(size: float) -> float:
    """How much two neighbours may overlap along an axis and still follow each other in flow (a negative margin)."""
    return min(12.0, max(FLOW_TOL, 0.1 * size))


def overlap(a, b) -> tuple[float, float]:
    """Overlap of two boxes along x and y (negative = the gap between them)."""
    return (min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]), min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))


def conflict(a, b) -> bool:
    """Boxes that overlap along both axes beyond the tolerance: they cannot both be laid out in flow."""
    ox, oy = overlap(a, b)
    return ox > _cut_tol(min(a[2], b[2])) and oy > _cut_tol(min(a[3], b[3]))


def partition(items: list[dict]) -> tuple[list[int], list[int]]:
    """items: {"box", "rank", "z", "force"} -> (flow, overlay) indices. Of overlapping siblings the one with the lowest
    rank (decoration < box < content < text) goes to overlay first, then the one in most overlaps, then the topmost;
    "force" puts an item in overlay whatever it overlaps (the shared header)."""
    over = {i for i, it in enumerate(items) if it.get("force")}
    hits = {i: {j for j in range(len(items)) if j != i and conflict(items[i]["box"], items[j]["box"])}
            for i in range(len(items))}
    while True:
        live = [i for i in range(len(items)) if i not in over and hits[i] - over]
        if not live:
            break
        over.add(min(live, key=lambda i: (items[i]["rank"], -len(hits[i] - over), -items[i]["z"])))
    return [i for i in range(len(items)) if i not in over], sorted(over)


def _bands(boxes, idxs: list[int], a: int) -> list[list[int]]:
    order = sorted(idxs, key=lambda i: (boxes[i][a], boxes[i][a] + boxes[i][2 + a]))
    bands: list[list[int]] = []
    end = small = 0.0
    for i in order:
        s, size = boxes[i][a], boxes[i][2 + a]
        if bands and s < end - _cut_tol(min(small, size)):
            bands[-1].append(i)
            end, small = max(end, s + size), min(small, size)
        else:
            bands.append([i])
            end, small = s + size, size
    return bands


def xy_cut(boxes, idxs: list[int] | None = None):
    """Recursive XY-cut of boxes that do not overlap: an index (one box), ("column", [...]) when they separate along y,
    else ("row", [...]) along x (rows of rows by recursion), ("abs", [...]) when neither axis separates them."""
    idxs = list(range(len(boxes))) if idxs is None else idxs
    if len(idxs) == 1:
        return idxs[0]
    for a, name in ((1, "column"), (0, "row")):
        bands = _bands(boxes, idxs, a)
        if len(bands) > 1:
            return name, [xy_cut(boxes, b) for b in bands]
    return "abs", sorted(idxs)


def union(boxes) -> list[float]:
    x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
    return [x0, y0, max(b[0] + b[2] for b in boxes) - x0, max(b[1] + b[3] for b in boxes) - y0]


def backdrop_css(css: dict) -> dict | None:
    """The declarations of a CSS box (manifest `box` node, CSS background) drawn by the element that holds the content
    instead (a group's panel, the stage, a popup frame): a border becomes an inset spread shadow on top of the other
    shadows, so it takes no layout room (the container's padding and absolute children stay where they are). None
    when it cannot be: `opacity` would fade the content too, and a see-through border over a background clipped to
    the padding box would show the background through it."""
    if "opacity" in css:
        return None
    out = {k: v for k, v in css.items() if k not in ("border", "background-clip")}
    if "border" in css:
        width, _, color = css["border"].split(" ", 2)
        if css.get("background-clip") == "padding-box" and color.startswith("rgba"):
            return None
        out["box-shadow"] = f"inset 0 0 0 {width} {color}" + (f", {css['box-shadow']}" if css.get("box-shadow") else "")
    elif css.get("background-clip"):
        out["background-clip"] = css["background-clip"]
    return out


def stack(direction: str, box, kids: list, pad: bool = True) -> tuple[dict, list[dict]]:
    """CSS of a flex container laying `kids` (boxes in flow order) out along `direction` inside `box`, and the CSS of
    each kid: padding = the insets of the content (pad=False: wrappers, tight around their kids), `gap` when the gaps
    are equal else margins, cross-axis offsets as margins or align-items / align-self when centred."""
    m = 1 if direction == "column" else 0
    c = 1 - m
    f = union(kids)
    ins = [0.0, 0.0, 0.0, 0.0]  # top right bottom left
    if pad:
        ins = [max(0.0, f[1] - box[1]), max(0.0, box[0] + box[2] - f[0] - f[2]),
               max(0.0, box[1] + box[3] - f[1] - f[3]), max(0.0, f[0] - box[0])]
    origin = (box[0] + ins[3], box[1] + ins[0])
    size = (box[2] - ins[1] - ins[3], box[3] - ins[0] - ins[2])
    cdecl: dict = {"display": "flex", "flex-direction": direction}
    kdecl: list[dict] = [{} for _ in kids]
    mprop, cprop = ("margin-top", "margin-left") if m == 1 else ("margin-left", "margin-top")
    gaps = [kids[i][m] - kids[i - 1][m] - kids[i - 1][2 + m] for i in range(1, len(kids))]
    first = kids[0][m] - origin[m]
    if abs(first) > 0.01:
        kdecl[0][mprop] = _px(first)
    if gaps:
        g = sum(gaps) / len(gaps)
        drift = max(abs(sum(gaps[:i + 1]) - g * (i + 1)) for i in range(len(gaps)))
        if drift <= TOL and g >= 0:  # equal (exactly: a fraction off resamples images); never a negative gap
            cdecl["gap"] = _px(g)
        else:
            for i, gp in enumerate(gaps, 1):
                if abs(gp) > 0.01:
                    kdecl[i][mprop] = _px(gp)
    off = [k[c] - origin[c] for k in kids]
    mid = [k[c] + k[2 + c] / 2 - (origin[c] + size[c] / 2) for k in kids]
    end = [origin[c] + size[c] - k[c] - k[2 + c] for k in kids]
    if all(abs(v) <= TOL for v in mid) and not all(abs(v) <= TOL for v in off):
        cdecl["align-items"] = "center"
    elif all(abs(v) <= TOL for v in end) and not all(abs(v) <= TOL for v in off):
        cdecl["align-items"] = "flex-end"
    else:
        cdecl["align-items"] = "flex-start"
        for i, (o, md) in enumerate(zip(off, mid)):
            if abs(md) <= TOL and abs(o) > TOL:
                kdecl[i]["align-self"] = "center"
            elif abs(o) > 0.01:
                kdecl[i][cprop] = _px(o)
    used = first + sum(k[2 + m] for k in kids) + sum(gaps)
    if used > size[m] + 0.01:  # content longer than the box (scroll content, art beyond the stage): never shrink it
        for d in kdecl:
            d["flex-shrink"] = "0"
    if any(v >= 0.005 for v in ins):
        cdecl["padding"] = " ".join(_px(v) for v in ins)
        cdecl["box-sizing"] = "border-box"
    return cdecl, kdecl


# ---------------------------------------------------------------------------------------------- scrollbars

_SCROLLBAR = re.compile(r"\b(scroll|scroll bar|scrollbars?|thanh cuon|cuon)\b")


def _words(s: str) -> str:
    return P.slugify(s or "").replace("_", " ")


def _thin(b) -> bool:
    short, long_ = min(b[2], b[3]), max(b[2], b[3])
    return 0 < short <= 30 and long_ >= 4 * short


def scrollbars(tree: list[dict]) -> list[dict]:
    """Scrollbar art drawn in the design: thin image/svg/box nodes or thin groups named scroll / scrollbar / thanh
    cuộn, and vertical thin pairs where a shorter thumb sits inside a track. (Horizontal track + fill pairs are
    progress bars as often as scrollbars, so they need the name.)"""
    found: list[dict] = []

    def named(n: dict) -> bool:
        parts = [p for p in (n.get("name") or "").split(",") if p.strip()]
        return bool(parts) and all(_SCROLLBAR.search(_words(p)) for p in parts)

    def walk(nodes: list[dict]) -> None:
        leaves = [n for n in nodes if n["type"] in ("image", "svg", "box") and n.get("box") and _thin(n["box"])]
        for n in nodes:
            if n["type"] == "background" or not n.get("box"):
                continue
            if _thin(n["box"]) and named(n):
                found.append(n)
            elif n["type"] == "group":
                walk(n["children"])
        for t in leaves:
            for k in leaves:
                tb, kb = t["box"], k["box"]
                if (k is not t and tb[3] > tb[2] and kb[3] > kb[2] and abs(tb[0] + tb[2] / 2 - kb[0] - kb[2] / 2) <= 3
                        and kb[1] >= tb[1] - 2 and kb[1] + kb[3] <= tb[1] + tb[3] + 2 and kb[3] < 0.9 * tb[3]):
                    found.extend(x for x in (t, k) if x not in found)
    walk(tree)
    return found


def dropped_scrollbars(manifest: dict, mp: dict, unit: str) -> set[str]:
    """Ids of the scrollbar art the draft leaves out: only in units with `scroll` containers in the mapping."""
    if not mp.get("scroll", {}).get(unit):
        return set()
    return {n["id"] for n in scrollbars(manifest["tree"]) if n.get("id")}


def _walk(nodes):
    for n in nodes:
        yield n
        yield from _walk(n.get("children", []))


def _attr(s: str) -> str:
    return _esc(s).replace('"', "&quot;")


def _overflow(axis: str) -> dict:
    return ({"overflow-x": "hidden", "overflow-y": "auto"} if axis == "y"
            else {"overflow-x": "auto", "overflow-y": "hidden"})


class Draft:
    def __init__(self, manifest: dict, font_table: dict, mp: dict, unit: str, text_tag: str | None = None,
                 scroll_host: bool = False):
        """text_tag: one tag for every text and run (popups: "div", out of reach of the base `p` / `span` rules);
        None: <p> for paragraphs, <span> otherwise. scroll_host: the unit is shown in a container that scrolls
        already (the large modal's content area, `haveScroll`): `scroll` entries add no second scroll box."""
        from . import mapping as M
        self.m, self.fonts, self.unit, self.text_tag = manifest, font_table, unit, text_tag
        self.fields = {k: v.get("field") for k, v in mp.get("elements", {}).get(unit, {}).items()}
        self.lists = {e: l["field"] for l in mp.get("lists", {}).get(unit, []) for e in l.get("elements", [])}
        self.list_sets = [set(l.get("elements", [])) for l in mp.get("lists", {}).get(unit, [])
                          if len(l.get("elements", [])) >= 2]
        self.anims = mp.get("animations", {}).get(unit, {})
        self.header = mp.get("header", {}).get(unit)
        self.split_ids = {x if isinstance(x, int) else x.get("id") for x in mp.get("split", [])}
        self.image_kinds = mp.get("images", {}).get(unit, {})
        self.scrolls = {e["id"]: e.get("axis", "y") for e in mp.get("scroll", {}).get(unit, [])
                        if isinstance(e, dict) and e.get("id")}
        self.scroll_host = scroll_host
        self.drop = dropped_scrollbars(manifest, mp, unit)
        tree = manifest.get("tree", [])
        self.detected = {k.get("id") for _, items in M._lists(tree, []) for k in items}
        w, h = manifest.get("size") or [1920, 1080]
        self.area = w * h
        texts = [n for n in _walk(tree) if n["type"] == "text" and n.get("box")]
        self.labelled: set[str] = set()  # images with a text label centred over them (button art, tab art)
        for n in _walk(tree):
            if n["type"] in ("image", "svg") and n.get("box") and n.get("id"):
                ix, iy, iw, ih = n["box"]
                for t in texts:
                    tx, ty, tw, th = t["box"]
                    ox, oy = overlap(n["box"], t["box"])
                    if (t.get("z", 0) > n.get("z", 0) and ox > 0 and oy > 0 and ox * oy >= 0.6 * tw * th
                            and tw >= 0.3 * iw and abs(tx + tw / 2 - ix - iw / 2) <= 0.25 * iw
                            and abs(ty + th / 2 - iy - ih / 2) <= 0.25 * ih):
                        self.labelled.add(n["id"])
                        break
        self.header_path: set[int] = set()  # id() of the header node and its ancestors: always overlays

        def find(nodes, path) -> bool:
            for n in nodes:
                if self.header is not None and n.get("id") == self.header:
                    self.header_path.update(id(x) for x in (*path, n))
                    return True
                if n["type"] == "group" and find(n["children"], (*path, n)):
                    return True
            return False
        find(tree, ())
        self.used: set[str] = set()
        self.css: list[str] = []
        self.keyframes: dict[str, str] = {}
        self.notes: list[str] = []
        self.kinds: dict[str, list[tuple[str, str]]] = {"content": [], "decor": []}  # (image id, why)
        self.ambiguous: dict[str, str] = {}  # image id -> why its class is a judgement call
        self.n_abs = 0
        self.n_flow = 0

    # ---------- naming
    def cls(self, base: str) -> str:
        b = re.sub(r"[^a-z0-9]+", "-", base.lower()).strip("-") or "el"
        if b[0].isdigit():
            b = "el-" + b
        name, n = b, 2
        while name in self.used:
            name = f"{b}-{n}"
            n += 1
        self.used.add(name)
        return name

    def name_for(self, n: dict) -> str:
        t = n["type"]
        if t == "text":
            return "text-" + P.slugify(n["content"])[:24]
        if t == "group":
            return P.slugify(n.get("name", "")) or n.get("id", "group")
        return n.get("id", t)

    # ---------- geometry
    def scroll_axis(self, n: dict) -> str | None:
        return None if self.scroll_host else self.scrolls.get(n.get("id"))

    def bounds(self, n: dict) -> list[float] | None:
        """Outer box of an element as it will be laid out (text: its computed line box; a scroll group: the part the
        PSD shows, i.e. its masked box when the mask cuts its content)."""
        if n["type"] == "group":
            bs = [b for b in (self.bounds(c) for c in n["children"] if c.get("id") not in self.drop) if b]
            if not bs:
                return None
            u = union(bs)
            if self.scroll_axis(n) and n.get("box"):
                raw = union([x["box"] for x in _walk(n["children"]) if x["type"] != "group" and x.get("box")])
                b = n["box"]
                cut = max(b[0] - raw[0], b[1] - raw[1], raw[0] + raw[2] - b[0] - b[2], raw[1] + raw[3] - b[1] - b[3])
                ox, oy = overlap(u, b)
                if cut > 2 and ox > 0 and oy > 0:  # its mask hides part of the content: the visible part is the box
                    return [max(u[0], b[0]), max(u[1], b[1]), ox, oy]
            return u
        if n["type"] == "text":
            return line_box(n, self.fonts)[0]
        return list(n["box"]) if n.get("box") else None

    def text_box(self, n: dict) -> tuple[list[float], dict]:
        return line_box(n, self.fonts)

    @staticmethod
    def zs(n: dict) -> tuple[float, float]:
        z = [x.get("z", 0) for x in _walk([n]) if x["type"] != "group"] or [0]
        return min(z), max(z)

    # ---------- images
    def image_kind(self, n: dict) -> tuple[str, str]:
        """("content" | "decor", why) of an image: the mapping `images` override, else content = mapped data, list
        items, split cuts and small item-like names; decor = everything else (frames, panels, ornaments, large
        artwork, button art under a text label)."""
        from .mapping import _ITEM
        nid = n.get("id")
        if self.image_kinds.get(nid) in ("content", "decor"):
            return self.image_kinds[nid], "mapping images"
        if (self.anims.get(nid) or {}).get("preset") == "shine":
            return "decor", "shine animation (its ::after needs a background element)"
        if nid in self.fields:
            return "content", "data field"
        if nid in self.lists:
            return "content", "mapping list item"
        if nid in self.detected:
            return "content", "item of a repeated list"
        if set(n.get("psd") or []) & self.split_ids:
            return "content", "split cut"
        parts = [p.strip() for p in (n.get("name") or "").split(",") if p.strip()]
        item = bool((len(parts) == 1 and (_ITEM.search(_words(parts[0])) or _ITEM.search(parts[0])))
                    or _ITEM.search(_words(re.sub(r"^[a-z0-9]+_", "", nid or ""))))
        b = n.get("box") or [0, 0, 0, 0]
        large = b[2] * b[3] > self.area / 16
        if nid in self.labelled:
            if item:
                self.ambiguous[nid] = f"{nid} decor: item-like name but a text label is drawn over it"
            return "decor", "art under a text label"
        if item and not large:
            if len(parts) != 1:
                self.ambiguous[nid] = f"{nid} content: item-like asset name over merged layers"
            return "content", "item-like name"
        if item:
            self.ambiguous[nid] = f"{nid} decor: item-like name but large ({round(b[2])}x{round(b[3])})"
        return "decor", "decoration"

    # ---------- css helpers
    def rule(self, sel: str, decls: dict) -> None:
        body = " ".join(f"{k}: {v};" for k, v in decls.items())
        self.css.append(f"{sel} {{ {body} }}")

    def slot(self) -> int:
        """Reserve the place of a container's rule: its flow CSS is known only after its children."""
        self.css.append("")
        return len(self.css) - 1

    def fill(self, i: int, sel: str, decls: dict) -> None:
        self.css[i] = f"{sel} {{ {' '.join(f'{k}: {v};' for k, v in decls.items())} }}"

    def motion_attr(self, nid: str | None, sel: str, src: str | None, has_transform_anim: bool = False) -> str:
        a = self.anims.get(nid or "")
        if not a:
            return ""
        preset = a["preset"]
        kind, kf, use = motion.PRESETS[preset]
        delay = a.get("delay")
        if kf:
            self.keyframes[preset] = kf
        if preset == "shine":
            if not src:
                self.notes.append(f"{nid}: shine needs an image, skipped")
                return ""
            mask = f"url('{src}') center / 100% 100% no-repeat"
            self.rule(f"{sel}::after", {
                "content": "''", "position": "absolute", "inset": "0", "pointer-events": "none",
                "background": "linear-gradient(110deg, transparent 40%, rgba(255,255,255,0.55) 50%, transparent 60%) no-repeat",
                "background-size": "250% 100%", "-webkit-mask": mask, "mask": mask,
                "animation": "shine 3s ease-in-out infinite" + (f" {delay}s" if delay else "")})
            return ' data-anim="shine"'
        if kind == "hover":
            base, _, pseudo = use.partition("&:")
            state, _, body = pseudo.partition("{")
            self.css.append(f"{sel} {{ {base.strip()} }}")
            self.css.append(f"{sel}:{state.strip()} {{ {body.rstrip('} ').strip()} }}")
            return f' data-anim="{preset}"'
        decl = re.sub(r"/\*.*?\*/", "", use).strip()
        if delay:
            decl += f" animation-delay: {delay}s;"
        self.css.append(f"{sel} {{ {decl} }}")
        return f' data-anim="{preset}"'

    # ---------- emit
    def rank(self, n: dict) -> int:
        """Which of two overlapping siblings stays in flow (the higher)."""
        t = n["type"]
        if t == "text":
            return 3
        if t == "group":
            return 2
        if t == "image":
            return 2 if self.image_kind(n)[0] == "content" else 0
        return 1

    def emit_children(self, nodes: list[dict], box: list[float], depth: int, base: str,
                      backdrop: bool = True) -> tuple[list[str], dict, str]:
        """Children of one container whose border box is `box` -> (html lines, the container's own CSS, attributes
        of the container: data-list when its flow content is exactly one list)."""
        items = []
        for n in nodes:
            if n["type"] == "background" or n.get("id") in self.drop:
                continue
            b = self.bounds(n)
            if b is None:
                continue
            lo, hi = self.zs(n)
            items.append({"n": n, "box": b, "z": hi, "zmin": lo, "rank": self.rank(n),
                          "force": id(n) in self.header_path})
        decls: dict = {}
        if backdrop and len(items) > 1:  # the panel a group's content sits on becomes the group's background
            low = min(items, key=lambda it: it["zmin"])
            n = low["n"]
            fits = all(abs(p - q) <= TOL for p, q in zip(low["box"], box)) and n.get("id") not in self.anims
            if (fits and n["type"] in ("image", "svg") and not n.get("error")
                    and self.image_kind(n)[0] == "decor"):
                decls.update({"background": f"url('{n['file']}') no-repeat", "background-size": "100% 100%"})
                self.kinds["decor"].append((n.get("id"), "panel under its group's content: group background"))
                items.remove(low)
            elif fits and n["type"] == "box" and backdrop_css(n["css"]) is not None:
                decls.update(backdrop_css(n["css"]))
                self.notes.append(f"CSS box {n.get('id')} (panel under its group's content): group background")
                items.remove(low)
        flow, over = partition(items)
        tree = xy_cut([it["box"] for it in items], flow) if flow else None
        rel: set[int] = set()
        under, above = [], []
        for o in sorted(over, key=lambda i: items[i]["zmin"]):
            hits = [f for f in flow if items[f]["zmin"] > items[o]["z"]
                    and min(overlap(items[f]["box"], items[o]["box"])) > 0.5]
            (under if hits else above).append(o)
            rel.update(hits)
        out: list[str] = []
        for i in under:
            out += self.emit_absolute(items[i], box, depth)
        attrs = ""
        if tree is not None:
            lines, cdecl, attrs = self.emit_flow(("column", [tree]) if isinstance(tree, int) else tree,
                                                 items, box, depth, base, rel, root=True)
            out += lines
            decls.update(cdecl)
        for i in above:
            out += self.emit_absolute(items[i], box, depth)
        if over or (tree is not None and not isinstance(tree, int) and tree[0] == "abs"):
            decls["position"] = "relative"
        return out, decls, attrs

    def emit_absolute(self, it: dict, box, depth: int) -> list[str]:
        b = it["box"]
        self.n_abs += 1
        return self.emit_node(it["n"], b, {"position": "absolute", "left": _px(b[0] - box[0]),
                                           "top": _px(b[1] - box[1])}, depth)

    def emit_flow(self, tree, items: list[dict], box, depth: int, base: str, rel: set[int],
                  root: bool = False) -> tuple[list[str], dict, str]:
        """One XY-cut node: (html lines of its children, its flex CSS, attributes of its element)."""
        pad = "  " * depth
        kind, kids = tree
        ids = {items[i]["n"].get("id") for i in self._leaves(tree)}
        lst = next((s for s in self.list_sets if s == ids), None)
        attrs = f' data-list="{self.lists[next(iter(lst))]}"' if lst is not None else ""
        out: list[str] = []
        if kind == "abs":  # no axis separates them (a pinwheel): absolute inside a box of their size
            for i in kids:
                out += self.emit_absolute(items[i], box, depth)
            return out, ({} if root else {"position": "relative"}), attrs
        if len(kids) > 2:  # a list among other things (a header row above it) gets its own wrapper
            sets = [{items[i]["n"].get("id") for i in self._leaves(k)} for k in kids]
            for s in self.list_sets:
                run = [j for j, ks in enumerate(sets) if ks <= s]
                if (1 < len(run) < len(kids) and run == list(range(run[0], run[-1] + 1))
                        and set().union(*(sets[j] for j in run)) == s):
                    kids = [*kids[:run[0]], (kind, kids[run[0]:run[-1] + 1]), *kids[run[-1] + 1:]]
                    break
        boxes = [union([items[i]["box"] for i in self._leaves(k)]) for k in kids]
        cdecl, kdecl = stack(kind, box, boxes, pad=root)
        axis = next((self.scrolls[x] for x in (lst or ()) if x in self.scrolls), None)
        if root and axis and base != "stage" and not self.scroll_host:  # the container holds just the list
            cdecl.update(_overflow(axis))
            self.notes.append(f"scroll: list{attrs.split('=')[1]} ({axis}) in .{base}")
        for k, kb, kd in zip(kids, boxes, kdecl):
            if isinstance(k, int):
                self.n_flow += 1
                out += self.emit_node(items[k]["n"], kb, {**kd, **({"position": "relative"} if k in rel else {})},
                                      depth)
                continue
            sids = {items[j]["n"].get("id") for j in self._leaves(k)}
            field = self.lists[next(iter(sids))] if any(s == sids for s in self.list_sets) else None
            wc = self.cls(P.slugify(field) if field else
                          f"{base}-{'row' if k[0] == 'row' else 'col' if k[0] == 'column' else 'box'}")
            slot = self.slot()
            sub, sdecl, sattrs = self.emit_flow(k, items, kb, depth + 1, base, rel)
            decl = {**kd, "width": _px(kb[2]), "height": _px(kb[3]), **sdecl}
            axis = next((self.scrolls[x] for x in sids if x in self.scrolls), None)
            if axis and sattrs and not self.scroll_host:  # a list that scrolls: its own wrapper is the scroll box
                decl.update(_overflow(axis))
                self.notes.append(f"scroll: list{sattrs.split('=')[1]} ({axis}) in .{wc}")
            self.fill(slot, f".{wc}", decl)
            out += [f'{pad}<div class="{wc}"{sattrs}>', *sub, f"{pad}</div>"]
        return out, cdecl, attrs

    def _leaves(self, tree):
        if isinstance(tree, int):
            yield tree
            return
        for k in tree[1]:
            yield from self._leaves(k)

    def emit_node(self, n: dict, b: list[float], pos: dict, depth: int, scroll: bool = True) -> list[str]:
        """One element with box `b` at `pos` (absolute left/top, or its flow margins)."""
        pad = "  " * depth
        t = n["type"]
        nid = n.get("id")
        axis = self.scroll_axis(n) if scroll else None
        if axis and t != "group":  # a scrolling element (a long text): a box of its size around it
            wc = self.cls(self.name_for(n) + "-scroll")
            self.rule(f".{wc}", {**pos, "width": _px(b[2]), "height": _px(b[3]), "display": "flex",
                                 "flex-direction": "column", "align-items": "flex-start", **_overflow(axis)})
            self.notes.append(f"scroll: {nid} ({axis}) in .{wc}")
            inner = self.emit_node(n, b, {"flex-shrink": "0"}, depth + 1, scroll=False)
            return [f'{pad}<div class="{wc}">', *inner, f"{pad}</div>"]
        c = self.cls(self.name_for(n))
        sel = f".{c}"
        attrs = ""
        if nid in self.fields:
            attrs += f' data-field="{self.fields[nid]}"'
        if nid is not None and nid == self.header:
            attrs += " data-header"
        if t == "group":
            slot = self.slot()
            kids_out, cdecl, kattrs = self.emit_children(n["children"], b, depth + 1, c)
            decl = {**pos, "width": _px(b[2]), "height": _px(b[3]), **cdecl}
            if pos.get("position"):
                decl["position"] = pos["position"]
            if axis:
                decl.update(_overflow(axis))
                self.notes.append(f"scroll: {nid} ({axis}) in .{c}, visible box {[round(v) for v in b]}")
            attrs += kattrs + self.motion_attr(nid, sel, None)
            self.fill(slot, sel, decl)
            return [f'{pad}<div class="{c}"{attrs}>', *kids_out, f"{pad}</div>"]
        if nid in self.lists:
            attrs += f' data-list="{self.lists[nid]}"'
        if t in ("image", "svg"):
            kind, why = self.image_kind(n)
            self.kinds[kind].append((nid, why))
            if (self.anims.get(nid or "") or {}).get("preset") == "shine" and not pos.get("position"):
                pos = {**pos, "position": "relative"}  # its ::after is placed over it
            if kind == "content":
                self.rule(sel, {**pos, "width": _px(b[2]), "height": _px(b[3]), "object-fit": "contain"})
                attrs += self.motion_attr(nid, sel, n["file"])
                alt = (self.fields.get(nid) or self.lists.get(nid)
                       or (n.get("name") or "").split(",")[0].strip() or nid or "")
                return [f'{pad}<img class="{c}" src="{n["file"]}" alt="{_attr(alt)}"{attrs}>']
            self.rule(sel, {**pos, "width": _px(b[2]), "height": _px(b[3]),
                            "background": f"url('{n['file']}') no-repeat", "background-size": "100% 100%"})
            attrs += self.motion_attr(nid, sel, n["file"])
            return [f'{pad}<div class="{c}"{attrs}></div>']
        if t == "box":
            self.rule(sel, {**pos, "width": _px(b[2]), "height": _px(b[3]), "box-sizing": "border-box", **n["css"]})
            attrs += self.motion_attr(nid, sel, None)
            return [f'{pad}<div class="{c}"{attrs}></div>']
        # text: the line box from the font metrics, its height fixed so the flow after it cannot move
        _, extra = self.text_box(n)
        face, _ = fonts.lookup(self.fonts, n["font_postscript"])
        css = dict(n["css"], **{"font-family": f"\"{face['family']}\"", "font-weight": face["weight"]})
        css.pop("text-align", None)
        align = n["css"].get("text-align", "left")
        wrap = None
        if n.get("transform"):  # rotate / skew around the ink centre, as Photoshop placed it
            px, py = n["transform"]["origin"]
            css["transform-origin"] = f"{_px(px - b[0])} {_px(py - b[1])}"
            anim = self.anims.get(nid or "")
            if anim and "transform" in "".join(motion.PRESETS[anim["preset"]][1:]):
                # the animation's transform would replace the static one: animate a wrapper instead
                wrap = self.cls(c + "-motion")
                self.rule(f".{wrap}", {**pos, "position": pos.get("position", "relative"),
                                       "width": _px(b[2]), "height": _px(b[3])})
                wrap_attrs = self.motion_attr(nid, f".{wrap}", None)
                pos = {"position": "absolute", "left": "0px", "top": "0px"}
        self.rule(sel, {"margin": "0", **pos, "width": _px(b[2]), "height": _px(b[3]), **css, "text-align": align,
                        **extra})
        if not wrap:
            attrs += self.motion_attr(nid, sel, None)
        runs = text_runs(n, self.fonts)
        if runs:  # one span per styled run; the element keeps the main style
            parts = []
            for k, r in enumerate(runs):
                rc = f"{c}__run{k + 1}"
                self.rule(f".{rc}", {"font-size": _px(r["size"]), "color": r["color"],
                                     "font-family": f"\"{r['family']}\"", "font-weight": r["weight"],
                                     **({"display": "inline"} if self.text_tag else {})})
                rt = self.text_tag or "span"
                parts.append(f'<{rt} class="{rc}">{_esc(r["text"])}</{rt}>')
            text = "".join(parts)
        else:
            text = "<br>".join(_esc(x) for x in n["content"].split("\n"))
        tag = self.text_tag or ("p" if "\n" in n["content"]
                                or b[3] > float(n["css"]["line-height"].rstrip("px")) * 1.5 else "span")
        el = f'<{tag} class="{c}" data-psd="{n["psd"]}"{attrs}>{text}</{tag}>'
        if wrap:
            return [f'{pad}<div class="{wrap}"{wrap_attrs}>', f"{pad}  {el}", f"{pad}</div>"]
        return [pad + el]

    def summary(self) -> list[str]:
        """Draft notes: flow / absolute counts, images per kind and why the ambiguous ones were classed so."""
        out = [f"layout: {self.n_flow} element(s) in flow, {self.n_abs} absolute (overlapping a sibling, or the header)"]
        nc, nd = len(self.kinds["content"]), len(self.kinds["decor"])
        if nc or nd:
            whys: dict[str, int] = {}
            for _, w in self.kinds["content"]:
                whys[w] = whys.get(w, 0) + 1
            out.append(f"images: {nc} <img> (content" + "".join(f", {v} {k}" for k, v in whys.items())
                       + f"), {nd} CSS background (decor)")
        if self.ambiguous:
            amb = list(self.ambiguous.values())
            out.append("images, ambiguous (override with mapping `images`): " + "; ".join(amb[:8])
                       + (f"; +{len(amb) - 8} more" if len(amb) > 8 else ""))
        if self.drop:
            out.append(f"scrollbar art left out (style the scrollbar in the project): {', '.join(sorted(self.drop))}")
        if self.scroll_host and self.scrolls:
            out.append(f"scroll: {', '.join(self.scrolls)} scroll(s) with the large modal's content area (haveScroll):"
                       " no second scroll box")
        return out


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def build(manifest: dict, font_table: dict, mp: dict, unit: str) -> tuple[str, str, list[str]]:
    """-> (html, css, notes) of the draft layout."""
    d = Draft(manifest, font_table, mp, unit)
    w, h = manifest["size"]
    stage = {"position": "relative", "width": _px(w), "height": _px(h), "overflow": "hidden"}
    bg = next((n for n in manifest["tree"] if n["type"] == "background" and not n.get("error")), None)
    if bg and bg.get("css"):  # a flat colour / gradient drawn by the stage itself
        stage.update(backdrop_css(bg["css"]) or {})
    elif bg:
        stage.update({"background": f"url('{bg['file']}') no-repeat", "background-size": "100% 100%"})
    slot = d.slot()
    body, decls, attrs = d.emit_children(manifest["tree"], [0, 0, w, h], 1, "stage", backdrop=False)
    decls.pop("position", None)
    d.fill(slot, ".stage", {**stage, **decls})
    html = "\n".join([f'<div class="stage"{attrs}>', *body, "</div>"])
    css = "\n".join([*d.keyframes.values(), *d.css])
    return html, css, [*d.summary(), *d.notes]
