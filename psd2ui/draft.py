"""Deterministic first layout (layout/llm/round_0.md) generated from the manifest, so the agent/model starts from a
page that already passes the checks instead of copying hundreds of numbers by hand.

- images/svgs/boxes: exact boxes; PSD groups become nested containers (children relative to their group)
- rows/columns of equal siblings with equal gaps become flex containers with `gap`
- text: the CSS line box is computed back from the PSD ink box with the font's real metrics (ascent/descent and
  glyph bounds of the actual characters), so it lands where Photoshop drew it; rotated / skewed text is placed at its
  unrotated ink box and gets the PSD transform as CSS `matrix()` around the ink centre
- mapping.json: data-field / data-list / data-anim, plus the animation CSS of the motion presets
What is left to the agent: semantic names, more flex/grid where it makes sense, buttons/links, popups.
"""

from __future__ import annotations

import re

from . import fonts, motion
from . import psd as P

TOL = 2  # px tolerance for "aligned" / "equal gap"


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


class Draft:
    def __init__(self, manifest: dict, font_table: dict, mp: dict, unit: str, text_tag: str | None = None):
        """text_tag: one tag for every text and run (popups: "div", out of reach of the base `p` / `span` rules);
        None: <p> for paragraphs, <span> otherwise."""
        self.m, self.fonts, self.unit, self.text_tag = manifest, font_table, unit, text_tag
        self.fields = {k: v.get("field") for k, v in mp.get("elements", {}).get(unit, {}).items()}
        self.lists = {e: l["field"] for l in mp.get("lists", {}).get(unit, []) for e in l.get("elements", [])}
        self.anims = mp.get("animations", {}).get(unit, {})
        self.header = mp.get("header", {}).get(unit)
        self.used: set[str] = set()
        self.css: list[str] = []
        self.keyframes: dict[str, str] = {}
        self.notes: list[str] = []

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
    def bounds(self, n: dict) -> list[float] | None:
        """Outer box of an element as it will be laid out (text: its computed line box)."""
        if n["type"] == "group":
            bs = [b for b in (self.bounds(c) for c in n["children"]) if b]
            if not bs:
                return None
            x0, y0 = min(b[0] for b in bs), min(b[1] for b in bs)
            return [x0, y0, max(b[0] + b[2] for b in bs) - x0, max(b[1] + b[3] for b in bs) - y0]
        if n["type"] == "text":
            return line_box(n, self.fonts)[0]
        return list(n["box"]) if n.get("box") else None

    def text_box(self, n: dict) -> tuple[list[float], dict]:
        return line_box(n, self.fonts)

    # ---------- css helpers
    def rule(self, sel: str, decls: dict) -> None:
        body = " ".join(f"{k}: {v};" for k, v in decls.items())
        self.css.append(f"{sel} {{ {body} }}")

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
    def flex_axis(self, kids: list[dict]) -> str | None:
        """'row' / 'column' when kids are >= 3 equal leaves with equal gaps along one axis."""
        leaves = [k for k in kids if k["type"] in ("image", "svg", "box") and k.get("box")]
        if len(leaves) != len(kids) or len(kids) < 3:
            return None
        bs = [k["box"] for k in kids]
        same = lambda vals: max(vals) - min(vals) <= TOL  # noqa: E731
        if same([b[2] for b in bs]) and same([b[3] for b in bs]):
            for axis, (p, q, s) in (("row", (0, 1, 2)), ("column", (1, 0, 3))):
                order = sorted(bs, key=lambda b: b[p])
                gaps = [order[i + 1][p] - order[i][p] - order[i][s] for i in range(len(order) - 1)]
                if same([b[q] for b in bs]) and same(gaps) and min(gaps) >= 0:
                    return axis
        return None

    def emit(self, nodes: list[dict], ox: float, oy: float, depth: int, in_flex: bool = False) -> list[str]:
        pad = "  " * depth
        out: list[str] = []
        for n in nodes:
            t = n["type"]
            if t == "background":
                continue
            b = self.bounds(n)
            if b is None:
                continue
            c = self.cls(self.name_for(n))
            sel = f".{c}"
            pos = {} if in_flex else {"position": "absolute", "left": _px(b[0] - ox), "top": _px(b[1] - oy)}
            attrs = ""
            nid = n.get("id")
            if nid in self.fields:
                attrs += f' data-field="{self.fields[nid]}"'
            if nid is not None and nid == self.header:
                attrs += " data-header"
            if t == "group":
                kids = n["children"]
                axis = self.flex_axis(kids)
                decl = {**pos, "width": _px(b[2]), "height": _px(b[3])}
                if axis:
                    order_key = 0 if axis == "row" else 1
                    kids = sorted(kids, key=lambda k: k["box"][order_key])
                    gap = kids[1]["box"][order_key] - kids[0]["box"][order_key] - kids[0]["box"][2 + order_key]
                    decl.update({"display": "flex", "flex-direction": axis, "gap": _px(gap)})
                list_names = {self.lists[k.get("id")] for k in kids if k.get("id") in self.lists}
                if len(list_names) == 1 and all(k.get("id") in self.lists for k in kids):
                    attrs += f' data-list="{list_names.pop()}"'
                self.rule(sel, decl)
                attrs += self.motion_attr(nid, sel, None)
                out.append(f'{pad}<div class="{c}"{attrs}>')
                out += self.emit(kids, b[0], b[1], depth + 1, in_flex=bool(axis))
                out.append(f"{pad}</div>")
                continue
            if nid in self.lists and "data-list" not in attrs:
                attrs += f' data-list="{self.lists[nid]}"'
            if t in ("image", "svg"):
                self.rule(sel, {**pos, "width": _px(b[2]), "height": _px(b[3]),
                                "background": f"url('{n['file']}') no-repeat", "background-size": "100% 100%"})
                attrs += self.motion_attr(nid, sel, n["file"])
                out.append(f'{pad}<div class="{c}"{attrs}></div>')
            elif t == "box":
                self.rule(sel, {**pos, "width": _px(b[2]), "height": _px(b[3]), "box-sizing": "border-box", **n["css"]})
                attrs += self.motion_attr(nid, sel, None)
                out.append(f'{pad}<div class="{c}"{attrs}></div>')
            elif t == "text":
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
                        self.rule(f".{wrap}", {**pos, "width": _px(b[2]), "height": _px(b[3])})
                        wrap_attrs = self.motion_attr(nid, f".{wrap}", None)
                        pos = {"position": "absolute", "left": "0px", "top": "0px"}
                self.rule(sel, {**pos, "width": _px(b[2]), "margin": "0", **css, "text-align": align, **extra})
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
                    out += [f'{pad}<div class="{wrap}"{wrap_attrs}>', f"{pad}  {el}", f"{pad}</div>"]
                else:
                    out.append(pad + el)
        return out


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def build(manifest: dict, font_table: dict, mp: dict, unit: str) -> tuple[str, str, list[str]]:
    """-> (html, css, notes) of the draft layout."""
    d = Draft(manifest, font_table, mp, unit)
    w, h = manifest["size"]
    stage = {"position": "relative", "width": _px(w), "height": _px(h), "overflow": "hidden"}
    bg = next((n for n in manifest["tree"] if n["type"] == "background" and not n.get("error")), None)
    if bg:
        stage.update({"background": f"url('{bg['file']}') no-repeat", "background-size": "100% 100%"})
    d.rule(".stage", stage)
    body = d.emit(manifest["tree"], 0, 0, 1)
    html = "\n".join(['<div class="stage">', *body, "</div>"])
    css = "\n".join([*d.keyframes.values(), *d.css])
    return html, css, d.notes
